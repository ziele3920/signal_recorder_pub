import importlib
import logging
from pathlib import Path
from typing import Any

from src.backend import device_settings
from src.plugins.devices.base_device import BaseDevice

logger = logging.getLogger(__name__)

class PluginsManager:
    """Manager for loading device plugins dynamically."""

    def get_available_device_plugins(self) -> list[dict[str, str]]:
        """
        Read devices.cfg for available device plugins.
        
        Returns:
            List of plugins with "directory_name" and "class_name" keys
        """
        config_path = Path(__file__).parent.parent / "plugins" / "devices" / "devices.cfg"
        if not config_path.exists():
            logger.warning(f"Config file not found: {config_path}")
            return []
        
        plugins = []
        with open(config_path, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    name_directory, name = line.split(",")
                    plugins.append({
                        "directory_name": name_directory.strip(),
                        "class_name": name.strip()
                    })
        return plugins

    def _load_device_class(self, directory_name: str, class_name: str):
        """Import and return a device plugin class.

        ``directory_name`` is a plugin directory under ``src/plugins/devices``
        (as in devices.cfg), or a full module path containing a dot, e.g. the
        test double ``tests.fakes.fake_device``, which must also load inside
        device worker processes.
        """
        if "." in directory_name:
            module_name = directory_name
        else:
            module_name = f"src.plugins.devices.{directory_name}"
        device_class = getattr(importlib.import_module(module_name), class_name)
        if not (isinstance(device_class, type) and issubclass(device_class, BaseDevice)):
            raise TypeError(f"{module_name}.{class_name} is not a BaseDevice subclass")
        return device_class

    def available_streams(self, directory_name: str, class_name: str) -> tuple[str, ...]:
        """Return the stream names a plugin class can expose.

        Used by the GUI to offer per-device stream selection without
        instantiating or connecting the device.

        Returns:
            Tuple of stream names, or an empty tuple if the class cannot be loaded.
        """
        try:
            device_class = self._load_device_class(directory_name, class_name)
            return tuple(device_class.available_streams())
        except Exception as e:
            logger.error(f"Failed to read streams for {class_name} from '{directory_name}': {e}")
            return ()

    def plugin_info(self, directory_name: str, class_name: str) -> dict:
        """How the GUI presents a plugin: ``{"description", "icon", "simulator"}``.

        Read from the class (``BaseDevice.DESCRIPTION``, ``ICON``, ``SIMULATOR``)
        without creating a device; the base defaults if the class cannot be loaded.
        """
        try:
            device_class = self._load_device_class(directory_name, class_name)
        except Exception as e:
            logger.error(f"Failed to read the description of {class_name} from '{directory_name}': {e}")
            device_class = BaseDevice
        return {
            "description": str(device_class.DESCRIPTION),
            "icon": str(device_class.ICON),
            "simulator": bool(device_class.SIMULATOR),
        }

    def config_schema(self, directory_name: str, class_name: str) -> tuple:
        """Return a device's settings (``ConfigField``s) for the GUI.

        The plugin's own settings, then the ones every device has
        (``device_settings.COMMON_SETTINGS``, e.g. the health check interval).

        Returns:
            Tuple of ConfigField, or an empty tuple if the class cannot be loaded.
        """
        try:
            device_class = self._load_device_class(directory_name, class_name)
            return tuple(device_class.config_schema()) + device_settings.COMMON_SETTINGS
        except Exception as e:
            logger.error(f"Failed to read settings of {class_name} from '{directory_name}': {e}")
            return ()

    def call_timeouts(self, directory_name: str, class_name: str, config: dict) -> dict[str, float]:
        """Seconds each lifecycle call of a plugin may take (``BaseDevice.call_timeouts``).

        Falls back to the defaults if the plugin can't be loaded here (its
        worker will then fail to build it anyway).
        """
        try:
            device_class = self._load_device_class(directory_name, class_name)
            _, plugin_config = device_settings.split(dict(config))
            return dict(device_class.call_timeouts(plugin_config))
        except Exception as e:
            logger.warning(f"Using default call timeouts for {class_name}: {e}")
            return dict(BaseDevice.CALL_TIMEOUTS)

    def validate_config(self, directory_name: str, class_name: str, config: dict) -> list[str]:
        """Return what is wrong with a device's settings, as messages (empty = valid).

        Lets the GUI check settings without instantiating the device.
        """
        try:
            device_class = self._load_device_class(directory_name, class_name)
        except Exception as e:
            return [f"Plugin {class_name} from '{directory_name}' cannot be loaded: {e}"]
        common, plugin_config = device_settings.split(dict(config))
        try:
            return list(device_class.validate_config(plugin_config)) + device_settings.problems(common)
        except Exception as e:
            logger.exception("Settings check of %s failed", class_name)
            return [f"Settings check of {class_name} failed: {e}"]

    def load_device_plugin(
        self,
        directory_name: str,
        class_name: str,
        *,
        device_name: str | None = None,
        init_kwargs: dict[str, Any] | None = None,
        streams: list[str] | None = None,
    ) -> BaseDevice | None:
        """
        Dynamically load a device plugin by name.

        Args:
            directory_name: Name of the plugin module directory (e.g., 'spectrum_c23_lsl')
            class_name: Name of class exported by plugin module
            device_name: Optional runtime device name for the created instance
            init_kwargs: Optional constructor keyword arguments
            streams: Optional list of enabled stream names passed to the constructor

        Returns:
            Device instance or None if loading failed
        """
        try:
            # Get the class
            device_class = self._load_device_class(directory_name, class_name)

            # New path: build instance from explicit kwargs. The settings every
            # device has are not constructor arguments: set them afterwards.
            common, ctor_kwargs = device_settings.split(dict(init_kwargs or {}))
            if device_name and "device_name" not in ctor_kwargs:
                ctor_kwargs["device_name"] = device_name
            if streams is not None and "streams" not in ctor_kwargs:
                ctor_kwargs["streams"] = list(streams)

            if ctor_kwargs:
                device = device_class(**ctor_kwargs)
            else:
                # Legacy fallback kept for compatibility with existing examples
                try:
                    device = device_class(class_name)
                except TypeError:
                    device = device_class()
            device_settings.apply(device, common)
            return device

        except Exception as e:
            logger.error(f"Failed to load plugin {class_name} from '{directory_name}': {e}")
            return None
