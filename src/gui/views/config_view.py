import json
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.gui.models.presets import (
    DEFAULT_OUTPUT_FORMAT, OUTPUT_FORMATS, SNIRF_HELP, DevicePreset, MarkerConfig, RecordingPreset,
)
from src.gui.services.preset_check import device_streams
from src.gui.views.device_settings_dialog import ConfigValidator, DeviceSettingsDialog
from src.gui.widgets import device_picker
from src.plugins.devices.config_schema import ConfigField
from src.ui_common import theme
from src.ui_common.icons import device_icon, set_icon
from src.ui_common.widgets import dialogs
from src.ui_common.widgets.chips import chip, icon_tile
from src.ui_common.widgets.flow_layout import FlowLayout
from src.ui_common.widgets.switch import Switch

# Markers 1-9 are sent with these keys during recording.
MARKER_KEYS = range(1, 10)


def _ghost_button(icon_name: str, tooltip: str) -> QPushButton:
    button = QPushButton()
    button.setProperty("role", "ghost")
    set_icon(button, icon_name)
    button.setToolTip(tooltip)
    button.setFixedSize(30, 28)
    return button


class DeviceRow(QFrame):
    """One device of the configuration, as a card.

    On/off switch (use it in the recording or not), the type's icon, the name
    (editable), the plugin, the streams it records, Configure and Remove. It
    carries the device's settings (``kwargs_data``) and stream selection
    (``enabled_streams``); when no selection is stored, every stream is selected.
    """

    changed = pyqtSignal()
    configure_requested = pyqtSignal(object)
    remove_requested = pyqtSignal(object)

    def __init__(self, device: DevicePreset, available: list[str], schema: tuple[ConfigField, ...],
                 icon_name: str, description: str):
        super().__init__()
        self.setProperty("role", "card")
        self.plugin_data = {"directory_name": device.directory_name, "class_name": device.class_name}
        self.class_name = device.class_name
        self.kwargs_data: dict[str, Any] = dict(device.init_kwargs)
        self.enabled_streams: list[str] = list(device.enabled_streams) if device.enabled_streams else list(available)
        self._schema = schema

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(10)
        self.use_switch = Switch(device.enabled)
        self.use_switch.setToolTip("Use this device in the recording")
        self.use_switch.toggled.connect(self._on_use_toggled)
        layout.addWidget(self.use_switch)

        self.body = QWidget()  # dimmed while the device is not used
        body = QHBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        body.addWidget(icon_tile(icon_name))
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self.name_edit = QLineEdit(device.device_name)
        self.name_edit.setProperty("role", "inline")
        self.name_edit.setPlaceholderText("Device name")
        self.name_edit.setToolTip("The device's name (also in the file names)")
        self.name_edit.textChanged.connect(self.changed.emit)
        self.type_label = theme.label(device.class_name, "caption")
        self.type_label.setContentsMargins(5, 0, 0, 0)  # under the name's text
        self.type_label.setToolTip(description or device.class_name)
        texts.addWidget(self.name_edit)
        texts.addWidget(self.type_label)
        names = QWidget()
        names.setFixedWidth(220)
        names.setLayout(texts)
        body.addWidget(names)
        chips = QWidget()
        self.chips = FlowLayout(chips)
        body.addWidget(chips, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.body, stretch=1)

        self.configure_button = set_icon(QPushButton("Configure"), "settings")
        self.configure_button.setToolTip("Select streams and edit device settings")
        self.configure_button.clicked.connect(lambda: self.configure_requested.emit(self))
        self.remove_button = _ghost_button("trash-2", "Remove this device")
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self))
        layout.addWidget(self.configure_button)
        layout.addWidget(self.remove_button)
        self.refresh()
        self._on_use_toggled(device.enabled, notify=False)

    def name(self) -> str:
        return self.name_edit.text().strip()

    def streams(self) -> list[str]:
        """The streams it records: the ticked ones, or for table settings the table's names."""
        row = DevicePreset("", self.class_name, "", self.kwargs_data, enabled_streams=list(self.enabled_streams))
        return device_streams(row, [], self._schema)

    def refresh(self) -> None:
        """Show the streams as chips, and the settings in the tooltip."""
        self.chips.clear()
        for name in self.streams() or ["no streams"]:
            self.chips.addWidget(chip(name))
        self.body.setToolTip(json.dumps(self.kwargs_data, ensure_ascii=True))

    def to_preset(self) -> DevicePreset:
        return DevicePreset(
            directory_name=str(self.plugin_data.get("directory_name", "")),
            class_name=str(self.plugin_data.get("class_name", "")),
            device_name=self.name(),
            init_kwargs=dict(self.kwargs_data),
            enabled=self.use_switch.isChecked(),
            enabled_streams=list(self.enabled_streams),
        )

    def _on_use_toggled(self, used: bool, notify: bool = True) -> None:
        if used:
            self.body.setGraphicsEffect(None)
        else:
            dim = QGraphicsOpacityEffect(self.body)
            dim.setOpacity(0.5)
            self.body.setGraphicsEffect(dim)
        if notify:
            self.changed.emit()


class MarkerRow(QFrame):
    """A marker: its number, its name (editable) and the key that sends it while recording."""

    changed = pyqtSignal()
    remove_requested = pyqtSignal(object)

    def __init__(self, number: int, name: str):
        super().__init__()
        self.setProperty("role", "card")
        self.number = number
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 4, 4)
        layout.setSpacing(8)
        badge = theme.label(str(number), "badge")
        badge.setFixedSize(24, 24)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(badge)
        self.name_edit = QLineEdit(name)
        self.name_edit.setProperty("role", "inline")
        self.name_edit.setPlaceholderText(str(number))
        self.name_edit.textChanged.connect(self.changed.emit)
        layout.addWidget(self.name_edit, stretch=1)
        self.key = str(number) if number in MARKER_KEYS else ""
        key_label = theme.label(self.key, "kbd")
        key_label.setFixedHeight(20)
        key_label.setVisible(bool(self.key))
        key_label.setToolTip(f"Press {self.key} during recording to send this marker")
        layout.addWidget(key_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.remove_button = _ghost_button("x", "Remove this marker")
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self))
        layout.addWidget(self.remove_button)

    def name(self) -> str:
        return self.name_edit.text().strip() or str(self.number)


class ConfigView(QWidget):
    """Screen 2: the editor of one recording configuration (preset).

    Opened from the configurations list (HomeView) to add or edit one: its name,
    session settings, devices and markers, in flat sections; Save, Cancel and
    Delete (in a footer that stays visible) hand the result back to MainWindow,
    and ``dirty_changed`` tells when there are unsaved changes (the header shows them). Device
    settings are not known here: each plugin declares them
    (``BaseDevice.config_schema()``) and checks them (``validate_config()``);
    the Configure popup (``DeviceSettingsDialog``) renders and stores them
    generically.
    """

    # (preset, the name it had when the editor opened, or None for a new one)
    save_requested = pyqtSignal(object, object)
    cancel_requested = pyqtSignal()
    delete_requested = pyqtSignal(str)
    dirty_changed = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)

        self._plugins: list[dict[str, str]] = []
        self._stream_options: dict[str, list[str]] = {}  # class_name -> stream names
        self._config_schemas: dict[str, tuple[ConfigField, ...]] = {}  # class_name -> settings
        self._plugin_info: dict[str, dict] = {}  # class_name -> icon, description, simulator
        self._config_validator: ConfigValidator | None = None
        # The configuration being edited: its stored name (None: new), the other
        # configurations' names, and how it looked when the editor opened.
        self._original_name: str | None = None
        self._other_names: set[str] = set()
        self._baseline: dict | None = None
        self._title = "Recording configuration"
        self._dirty = False
        self._loading = False
        self.device_rows: list[DeviceRow] = []
        self.marker_rows: list[MarkerRow] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        scroll = QScrollArea()
        scroll.setObjectName("editorScroll")
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        root.addWidget(scroll, stretch=1)
        page = QVBoxLayout(content)
        page.setContentsMargins(16, 14, 16, 14)
        page.setSpacing(12)

        # ---- general ----
        general = QFrame()
        general.setProperty("role", "panel")
        grid = QGridLayout(general)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Name of this configuration")
        self.output_dir_edit = QLineEdit("./recordings")
        browse_button = set_icon(QPushButton("Browse"), "folder-open")
        browse_button.clicked.connect(self._browse_output_dir)
        self.experiment_edit = QLineEdit()
        self.experiment_edit.setPlaceholderText("None")
        self.experiment_edit.setToolTip(
            "Launcher of an experiment (e.g. start.bat of a CortiDesigner package), started "
            "when recording runs and every device shows data. Empty: no experiment."
        )
        experiment_browse = set_icon(QPushButton("Browse"), "folder-open")
        experiment_browse.clicked.connect(self._browse_experiment)
        self.experiment_none_button = QPushButton("None")
        self.experiment_none_button.setToolTip("No experiment")
        self.experiment_none_button.clicked.connect(self.experiment_edit.clear)
        self.output_format_combo = QComboBox()
        for key, (name, _) in OUTPUT_FORMATS.items():
            self.output_format_combo.addItem(name, key)
        self.output_format_help = theme.label("", "caption")
        self.output_format_help.setWordWrap(True)
        self.output_format_combo.currentIndexChanged.connect(self._output_format_changed)
        self.output_format_combo.setFixedWidth(170)
        # The choice (and, for HDF5, the SNIRF switch) on a line; its explanation on the next row.
        output_format_row = QWidget()
        output_format_layout = QHBoxLayout(output_format_row)
        output_format_layout.setContentsMargins(0, 0, 0, 0)
        output_format_layout.setSpacing(12)
        output_format_layout.addWidget(self.output_format_combo)
        self.snirf_check = QCheckBox("Add a SNIRF group (fNIRS)")
        self.snirf_check.setToolTip(SNIRF_HELP)
        self.snirf_check.toggled.connect(self._changed)
        output_format_layout.addWidget(self.snirf_check)
        output_format_layout.addStretch(1)
        # Ignored width: the long text wraps instead of widening the panel.
        self.output_format_help.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for row, (label, widgets) in enumerate((
            ("Name", [self.name_edit]),
            ("Output directory", [self.output_dir_edit, browse_button]),
            ("Output format", [output_format_row]),
            ("", [self.output_format_help]),
            ("Experiment", [self.experiment_edit, experiment_browse, self.experiment_none_button]),
        )):
            grid.addWidget(theme.label(label, "muted"), row, 0)
            span = 3 if len(widgets) == 1 else 1
            grid.addWidget(widgets[0], row, 1, 1, span)
            for column, widget in enumerate(widgets[1:], start=2):
                grid.addWidget(widget, row, column)
        grid.setColumnStretch(1, 1)
        self._explain_output_format()
        page.addWidget(general)
        for edit in (self.name_edit, self.output_dir_edit, self.experiment_edit):
            edit.textChanged.connect(self._changed)

        # The plot settings are kept with the configuration (not edited here).
        self.plot_window_spin = QDoubleSpinBox()
        self.plot_window_spin.setRange(2.0, 600.0)
        self.plot_window_spin.setValue(20.0)
        self.plot_update_spin = QSpinBox()
        self.plot_update_spin.setRange(50, 5000)
        self.plot_update_spin.setValue(250)

        # ---- devices | markers ----
        columns = QHBoxLayout()
        columns.setSpacing(12)
        devices = QFrame()
        devices.setProperty("role", "panel")
        devices_layout = QVBoxLayout(devices)
        devices_layout.setContentsMargins(14, 12, 14, 14)
        devices_layout.setSpacing(8)
        header = QHBoxLayout()
        self.devices_title = theme.section_label("Devices")
        header.addWidget(self.devices_title)
        header.addStretch(1)
        self.add_device_button = set_icon(QPushButton("Add device"), "plus")
        self.add_device_button.clicked.connect(self._add_device)
        header.addWidget(self.add_device_button)
        devices_layout.addLayout(header)
        self._device_rows_layout = QVBoxLayout()
        self._device_rows_layout.setSpacing(6)
        devices_layout.addLayout(self._device_rows_layout)
        self.no_devices_label = theme.label("No devices yet. Add device adds one.", "muted")
        self.no_devices_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        devices_layout.addWidget(self.no_devices_label)
        devices_layout.addStretch(1)
        columns.addWidget(devices, stretch=1)

        markers = QFrame()
        markers.setProperty("role", "panel")
        markers.setFixedWidth(340)
        markers_layout = QVBoxLayout(markers)
        markers_layout.setContentsMargins(14, 12, 14, 14)
        markers_layout.setSpacing(6)
        header = QHBoxLayout()
        self.markers_title = theme.section_label("Markers")
        header.addWidget(self.markers_title)
        header.addStretch(1)
        self.reset_markers_button = QPushButton("Reset")
        self.reset_markers_button.setToolTip("Markers 1–5, named 1–5")
        self.reset_markers_button.clicked.connect(self._reset_markers)
        self.add_marker_button = set_icon(QPushButton("Add"), "plus")
        self.add_marker_button.setToolTip("Add a marker with the next number")
        self.add_marker_button.clicked.connect(self._add_marker_row_default)
        header.addWidget(self.reset_markers_button)
        header.addWidget(self.add_marker_button)
        markers_layout.addLayout(header)
        self._marker_rows_layout = QVBoxLayout()
        self._marker_rows_layout.setSpacing(4)
        markers_layout.addLayout(self._marker_rows_layout)
        markers_layout.addStretch(1)
        columns.addWidget(markers)
        page.addLayout(columns, stretch=1)

        # ---- footer ----
        footer = QFrame()
        footer.setObjectName("editorFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(16, 10, 16, 10)
        footer_layout.setSpacing(8)
        self.delete_button = QPushButton("Delete")
        self.delete_button.setProperty("role", "danger")
        set_icon(self.delete_button, "trash-2")
        self.delete_button.clicked.connect(self._emit_delete)
        footer_layout.addWidget(self.delete_button)
        footer_layout.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        self.save_button = QPushButton("Save")
        self.save_button.setProperty("role", "primary")
        set_icon(self.save_button, "check")
        self.save_button.clicked.connect(self._emit_save)
        footer_layout.addWidget(self.cancel_button)
        footer_layout.addWidget(self.save_button)
        root.addWidget(footer)

        self._reset_markers()
        self._update_counts()

    # ---- plugins -----------------------------------------------------------
    def set_plugins(self, plugins: list[dict[str, str]]) -> None:
        self._plugins = list(plugins)

    def set_stream_options(self, options: dict[str, list[str]]) -> None:
        """Set the selectable stream names per plugin class name."""
        self._stream_options = {name: list(streams) for name, streams in options.items()}

    def set_config_schemas(self, schemas: dict[str, tuple[ConfigField, ...]]) -> None:
        """Set the declared settings per plugin class name."""
        self._config_schemas = {name: tuple(schema) for name, schema in schemas.items()}

    def set_plugin_info(self, info: dict[str, dict]) -> None:
        """How each plugin is presented (``PluginsManager.plugin_info``), by class name."""
        self._plugin_info = dict(info)

    def set_config_validator(self, validator: ConfigValidator | None) -> None:
        """Set the function that checks a device's settings before it is used."""
        self._config_validator = validator

    # ---- the configuration ----------------------------------------------------
    def title(self) -> str:
        """``Edit configuration`` or ``New configuration`` (shown in the header bar)."""
        return self._title

    def edit_preset(self, preset: RecordingPreset, original_name: str | None, other_names) -> None:
        """Open ``preset`` for editing.

        Args:
            original_name: Its stored name, or None for a new configuration.
            other_names: The names of the other configurations (a name must be unique).
        """
        self._original_name = original_name
        self._other_names = {name.casefold() for name in other_names if name != original_name}
        self._title = "Edit configuration" if original_name else "New configuration"
        self.delete_button.setVisible(original_name is not None)
        self.load_preset(preset)
        self._baseline = self.current_preset().to_dict()
        self._changed()

    def has_unsaved_changes(self) -> bool:
        return self._baseline is not None and self.current_preset().to_dict() != self._baseline

    def load_preset(self, preset: RecordingPreset) -> None:
        self._loading = True
        try:
            self.name_edit.setText(preset.name)
            self.output_dir_edit.setText(preset.output_dir)
            self.experiment_edit.setText(preset.experiment_path)
            self.set_output_format(preset.output_format)
            self.snirf_check.setChecked(preset.hdf5_snirf)
            self.plot_window_spin.setValue(preset.plot_window_s)
            self.plot_update_spin.setValue(preset.plot_update_interval_ms)
            for row in list(self.device_rows):
                self._drop_device_row(row)
            for device in preset.devices:
                self._append_device_row(device)
            self._clear_markers()
            for marker in preset.markers:
                self._append_marker_row(marker.number, marker.name)
        finally:
            self._loading = False
        self._changed()

    def current_preset(self, fallback_name: str = "") -> RecordingPreset | None:
        return RecordingPreset(
            name=self.name_edit.text().strip() or fallback_name,
            output_dir=self.output_dir_edit.text().strip() or "./recordings",
            plot_window_s=float(self.plot_window_spin.value()),
            plot_update_interval_ms=int(self.plot_update_spin.value()),
            devices=[row.to_preset() for row in self.device_rows],
            markers=[MarkerConfig(number=row.number, name=row.name()) for row in self.marker_rows],
            experiment_path=self.experiment_edit.text().strip(),
            output_format=self.output_format_combo.currentData() or DEFAULT_OUTPUT_FORMAT,
            hdf5_snirf=self.snirf_check.isChecked(),
        )

    def _changed(self, *_args) -> None:
        """Something was edited: update the counts; tell when unsaved changes appear or go."""
        if self._loading:
            return
        self._update_counts()
        dirty = self.has_unsaved_changes()
        if dirty != self._dirty:
            self._dirty = dirty
            self.dirty_changed.emit(dirty)

    def _update_counts(self) -> None:
        self.devices_title.setText(f"DEVICES · {len(self.device_rows)}")
        self.markers_title.setText(f"MARKERS · {len(self.marker_rows)}")
        self.no_devices_label.setVisible(not self.device_rows)

    # ---- session settings --------------------------------------------------
    def set_output_format(self, key: str) -> None:
        index = self.output_format_combo.findData(key)
        self.output_format_combo.setCurrentIndex(index if index >= 0 else
                                                 self.output_format_combo.findData(DEFAULT_OUTPUT_FORMAT))

    def _output_format_changed(self, *_args) -> None:
        self._explain_output_format()
        self._changed()

    def _explain_output_format(self) -> None:
        """The chosen format's explanation next to it."""
        key = self.output_format_combo.currentData()
        text = OUTPUT_FORMATS.get(key, ("", ""))[1]
        if key == "hdf5":
            text += " " + SNIRF_HELP
        self.output_format_help.setText(text)
        self.snirf_check.setVisible(key == "hdf5")  # a SNIRF group is part of the HDF5 file

    def _browse_output_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Choose output directory")
        if selected:
            self.output_dir_edit.setText(selected)

    def _browse_experiment(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self, "Choose the experiment's launcher", self.experiment_edit.text().strip(),
            "Experiment launcher (*.bat *.cmd)",
        )
        if selected:
            self.experiment_edit.setText(selected)

    # ---- save / delete -------------------------------------------------------
    def _emit_save(self) -> None:
        preset = self.current_preset()
        if not preset.name:
            dialogs.inform(self, "Name missing", "Give the configuration a name.")
            return
        if preset.name.casefold() in self._other_names:
            dialogs.inform(
                self, "Name already used",
                f"A configuration named '{preset.name}' already exists. Choose another name.",
            )
            return
        self.save_requested.emit(preset, self._original_name)

    def mark_saved(self) -> None:
        """The current state is saved: nothing to lose any more."""
        self._original_name = self.current_preset().name
        self._baseline = self.current_preset().to_dict()
        self._changed()

    def _emit_delete(self) -> None:
        if self._original_name:
            self.delete_requested.emit(self._original_name)

    # ---- markers ---------------------------------------------------------------
    def _append_marker_row(self, number: int, name: str) -> MarkerRow:
        row = MarkerRow(number, name)
        row.changed.connect(self._changed)
        row.remove_requested.connect(self._remove_marker_row)
        self._marker_rows_layout.addWidget(row)
        self.marker_rows.append(row)
        self._changed()
        return row

    def _add_marker_row_default(self) -> None:
        number = max((row.number for row in self.marker_rows), default=0) + 1
        self._append_marker_row(number, str(number))

    def _remove_marker_row(self, row: MarkerRow) -> None:
        self.marker_rows.remove(row)
        self._marker_rows_layout.removeWidget(row)
        row.hide()
        row.deleteLater()
        self._changed()

    def _clear_markers(self) -> None:
        for row in list(self.marker_rows):
            self._remove_marker_row(row)

    def _reset_markers(self) -> None:
        self._clear_markers()
        for number in range(1, 6):
            self._append_marker_row(number, str(number))

    # ---- devices ----------------------------------------------------------------
    def _add_device(self) -> None:
        if not self._plugins:
            dialogs.inform(self, "No plugins", "No device plugins were found.")
            return
        plugin = device_picker.choose_plugin(self, self._plugins, self._plugin_info)
        if not plugin:
            return
        self._append_device_row(DevicePreset(
            directory_name=plugin["directory_name"],
            class_name=plugin["class_name"],
            device_name=self._unused_device_name(plugin["class_name"]),
            init_kwargs=self._default_settings(plugin["class_name"]),
            enabled=True,
        ))

    def _unused_device_name(self, base: str) -> str:
        """``base``, or ``base-2``, ``base-3``… if a row already uses it (ignoring case)."""
        used = {row.name().casefold() for row in self.device_rows}
        name, suffix = base, 2
        while name.casefold() in used:
            name, suffix = f"{base}-{suffix}", suffix + 1
        return name

    def _append_device_row(self, device: DevicePreset) -> DeviceRow:
        info = self._plugin_info.get(device.class_name, {})
        row = DeviceRow(
            device,
            self._stream_options.get(device.class_name, []),
            self._config_schemas.get(device.class_name, ()),
            device_icon(info.get("icon", "")),
            info.get("description", ""),
        )
        row.changed.connect(self._changed)
        row.configure_requested.connect(self._open_config_dialog)
        row.remove_requested.connect(self._remove_device_row)
        self._device_rows_layout.addWidget(row)
        self.device_rows.append(row)
        self._changed()
        return row

    def _remove_device_row(self, row: DeviceRow) -> None:
        self._drop_device_row(row)
        self._changed()

    def _drop_device_row(self, row: DeviceRow) -> None:
        self.device_rows.remove(row)
        self._device_rows_layout.removeWidget(row)
        row.hide()
        row.deleteLater()

    def _open_config_dialog(self, row: DeviceRow) -> None:
        """Open the device's Configure popup (streams and settings); keep the result on OK."""
        dialog = DeviceSettingsDialog(
            self,
            device_name=row.name(),
            directory_name=row.plugin_data["directory_name"],
            class_name=row.class_name,
            available_streams=self._stream_options.get(row.class_name, []),
            enabled_streams=row.enabled_streams,
            schema=self._config_schemas.get(row.class_name, ()),
            settings=row.kwargs_data,
            validator=self._config_validator,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            row.kwargs_data = dialog.settings()
            row.enabled_streams = dialog.streams()
            row.refresh()
            self._changed()

    def _default_settings(self, class_name: str) -> dict[str, Any]:
        """The declared settings of a plugin with their defaults, for a new device row."""
        return {
            setting.key: setting.default_value()
            for setting in self._config_schemas.get(class_name, ())
        }
