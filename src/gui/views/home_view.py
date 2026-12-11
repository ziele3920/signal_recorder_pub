import copy
import html
from pathlib import Path

from PyQt6.QtCore import QEvent, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.gui.models.presets import OUTPUT_FORMATS, DevicePreset, RecordingPreset
from src.gui.services.last_session import last_session
from src.gui.services.preset_check import device_streams
from src.plugins.devices.config_schema import ConfigField
from src.ui_common import theme
from src.ui_common.icons import device_icon, icon, set_icon
from src.ui_common.widgets.chips import chip, icon_tile
from src.ui_common.widgets.flow_layout import FlowLayout
from src.ui_common.widgets.switch import Switch

NAME_ROLE = Qt.ItemDataRole.UserRole


def experiment_name(path: str) -> str:
    """The experiment's folder name, e.g. ``bh`` for ``…/bh/start.bat``."""
    return Path(path).parent.name or Path(path).name


def preset_summary(preset: RecordingPreset, switched: bool = False) -> str:
    """The list row's second line, e.g. ``2 devices · experiment bh``.

    ``preset`` is as it will start (see ``HomeView.for_start``); ``switched``: some of
    its devices are switched on or off for this run only.
    """
    used = sum(1 for device in preset.devices if device.enabled)
    devices = "no device used" if used == 0 else f"{used} device" + ("" if used == 1 else "s")
    if switched:
        devices += " this run"
    experiment = f"experiment {experiment_name(preset.experiment_path)}" if preset.experiment_path else "no experiment"
    return f"{devices} · {experiment}"


class PresetRow(QWidget):
    """A configuration in the list: name, summary and the icons of its devices."""

    def __init__(self, preset: RecordingPreset, icon_names: list[str], switched: bool = False):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self.name_label = theme.label(preset.name, "row-title")
        self.summary_label = theme.label(preset_summary(preset, switched), "caption")
        texts.addWidget(self.name_label)
        texts.addWidget(self.summary_label)
        layout.addLayout(texts, stretch=1)
        self.icon_names = icon_names[:4]
        for name in self.icon_names:
            mark = QLabel()
            mark.setPixmap(icon(name, theme.TOKENS.muted).pixmap(QSize(14, 14)))
            layout.addWidget(mark)


class DeviceCard(QFrame):
    """A device of the selected configuration: a switch, icon, name, plugin, streams.

    The switch says whether the next start uses the device; it starts as the
    configuration says (``device.enabled``) unless it was switched for this run
    (``used``), which never changes the configuration. Dimmed when not used.
    """

    use_toggled = pyqtSignal(str, bool)  # device name, used

    def __init__(self, device: DevicePreset, streams: list[str], icon_name: str, description: str,
                 used: bool | None = None):
        super().__init__()
        self.setProperty("role", "card")
        self.device_name = device.device_name
        self.class_name = device.class_name
        self.streams = list(streams)
        self.saved_used = device.enabled
        self.used = device.enabled if used is None else used
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)
        self.use_switch = Switch(self.used)
        self.use_switch.setToolTip("Use this device in the next recording (the configuration is not changed)")
        self.use_switch.toggled.connect(self._on_use_toggled)
        layout.addWidget(self.use_switch)

        self.body = QWidget()  # dimmed while the device is not used
        self.body.setToolTip(description or device.class_name)
        body = QHBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        body.addWidget(icon_tile(icon_name))
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(theme.label(device.device_name, "row-title"))
        texts.addWidget(theme.label(device.class_name, "caption"))
        names = QWidget()
        names.setFixedWidth(200)
        names.setLayout(texts)
        body.addWidget(names)
        chips = QWidget()
        self.chips = FlowLayout(chips)
        for stream in streams or ["no streams"]:
            self.chips.addWidget(chip(stream))
        body.addWidget(chips, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.state_chip = chip("", "off")
        body.addWidget(self.state_chip, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.body, stretch=1)
        self._show_state()

    def set_used(self, used: bool) -> None:
        """Switch it without telling anyone (e.g. another card of the same name was switched)."""
        self.use_switch.blockSignals(True)
        self.use_switch.setChecked(used)
        self.use_switch.blockSignals(False)
        self.used = used
        self._show_state()

    def state_text(self) -> str:
        """What the chip at the end says: why it is (not) used, or nothing."""
        if self.used == self.saved_used:
            return "" if self.used else "not used"
        return "on for this run" if self.used else "off for this run"

    def _on_use_toggled(self, used: bool) -> None:
        self.used = used
        self._show_state()
        self.use_toggled.emit(self.device_name, used)

    def _show_state(self) -> None:
        text = self.state_text()
        self.state_chip.setText(text)
        self.state_chip.setVisible(bool(text))
        if self.used:
            self.body.setGraphicsEffect(None)
        else:
            dim = QGraphicsOpacityEffect(self.body)
            dim.setOpacity(0.55)
            self.body.setGraphicsEffect(dim)


class HomeView(QWidget):
    """Screen 1: pick a configuration (preset), add or edit one, or start recording.

    Left: a search field, the configurations (name, summary, device icons) and the
    buttons; Edit, Start and the ⋯ menu (Edit, Duplicate, Delete, Open output
    folder; also on right-click) need a selected configuration. Double-click
    edits, Enter starts. Right: its details, read-only — the last recording made
    with it, output directory, experiment, device cards and markers — except the
    device cards' switches: they choose the devices of the next start without
    changing the configuration, and are kept per configuration until the app
    closes (Reset goes back to the configuration's choice); ``for_start`` applies
    them.
    """

    add_requested = pyqtSignal()
    edit_requested = pyqtSignal(str)
    start_requested = pyqtSignal(str)
    selection_changed = pyqtSignal(str)
    duplicate_requested = pyqtSignal(str)
    delete_requested = pyqtSignal(str)
    open_folder_requested = pyqtSignal(str)  # an output directory

    def __init__(self, parent=None):
        super().__init__(parent)
        self._presets: dict[str, RecordingPreset] = {}
        self._stream_options: dict[str, list[str]] = {}
        self._config_schemas: dict[str, tuple[ConfigField, ...]] = {}
        self._plugin_info: dict[str, dict] = {}
        self._busy = False
        self.device_cards: list[DeviceCard] = []
        # Configuration name -> {device name: used}, only where it differs from the configuration
        self._run_switches: dict[str, dict[str, bool]] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        # ---- left: search, list, buttons ----
        left = QFrame()
        left.setProperty("role", "panel")
        left.setFixedWidth(340)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search configurations")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.addAction(icon("search", theme.TOKENS.muted), QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.textChanged.connect(self._apply_filter)
        left_layout.addWidget(self.search_edit)

        self.preset_list = QListWidget()
        self.preset_list.setObjectName("presetList")
        self.preset_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.preset_list.currentItemChanged.connect(self._on_current_changed)
        self.preset_list.itemDoubleClicked.connect(lambda _item: self._emit_for_selection(self.edit_requested))
        self.preset_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.preset_list.customContextMenuRequested.connect(self._show_context_menu)
        self.preset_list.installEventFilter(self)
        left_layout.addWidget(self.preset_list, stretch=1)
        self.no_match_label = theme.label("No configuration matches.", "muted")
        self.no_match_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_match_label.hide()
        left_layout.addWidget(self.no_match_label)

        self.add_button = set_icon(QPushButton("Add configuration"), "plus")
        self.add_button.clicked.connect(self.add_requested.emit)
        self.edit_button = set_icon(QPushButton("Edit configuration"), "pencil")
        self.edit_button.clicked.connect(lambda: self._emit_for_selection(self.edit_requested))
        self.more_button = set_icon(QPushButton(), "ellipsis")
        self.more_button.setToolTip("More: duplicate, delete, open the output folder")
        self.more_button.clicked.connect(self._show_more_menu)
        self.start_button = QPushButton("Start recording")
        self.start_button.setProperty("role", "primary")
        self.start_button.setProperty("large", True)
        set_icon(self.start_button, "play")
        self.start_button.setToolTip("Start recording with the selected configuration (Enter)")
        self.start_button.clicked.connect(lambda: self._emit_for_selection(self.start_requested))
        left_layout.addWidget(self.add_button)
        edit_row = QHBoxLayout()
        edit_row.setSpacing(8)
        edit_row.addWidget(self.edit_button, stretch=1)
        edit_row.addWidget(self.more_button)
        left_layout.addLayout(edit_row)
        left_layout.addWidget(self.start_button)
        root.addWidget(left)

        # ---- right: details ----
        right = QFrame()
        right.setProperty("role", "panel")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(1, 1, 1, 1)  # inside the panel's border
        self.empty_label = theme.label("Select a configuration, or add one.", "muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_layout.addWidget(self.empty_label)

        scroll = QScrollArea()
        scroll.setObjectName("detailsScroll")  # transparent, on the panel
        scroll.setWidgetResizable(True)
        self._details_widget = QWidget()
        scroll.setWidget(self._details_widget)
        self._details_scroll = scroll
        right_layout.addWidget(scroll, stretch=1)
        details = QVBoxLayout(self._details_widget)
        details.setContentsMargins(20, 16, 20, 16)
        details.setSpacing(14)

        heading = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.name_label = theme.label("", "title")
        self.last_session_label = theme.label("", "caption")
        texts.addWidget(self.name_label)
        texts.addWidget(self.last_session_label)
        heading.addLayout(texts, stretch=1)
        self.open_folder_button = set_icon(QPushButton("Open recordings"), "folder-open")
        self.open_folder_button.setToolTip("Open the output directory")
        self.open_folder_button.clicked.connect(self._open_selected_folder)
        heading.addWidget(self.open_folder_button, alignment=Qt.AlignmentFlag.AlignTop)
        details.addLayout(heading)

        facts = QGridLayout()
        facts.setHorizontalSpacing(16)
        facts.setVerticalSpacing(8)
        self.output_dir_label = theme.label("", "mono")
        self.output_format_label = theme.label("", "mono")
        self.experiment_label = theme.label("", "mono")
        for row, (name, value) in enumerate((("Output directory", self.output_dir_label),
                                             ("Output format", self.output_format_label),
                                             ("Experiment", self.experiment_label))):
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setWordWrap(True)
            facts.addWidget(theme.label(name, "muted"), row, 0)
            facts.addWidget(value, row, 1)
        facts.setColumnStretch(1, 1)
        details.addLayout(facts)

        devices_heading = QHBoxLayout()
        devices_heading.setSpacing(8)
        self.devices_title = theme.section_label("Devices")
        devices_heading.addWidget(self.devices_title)
        devices_heading.addStretch(1)
        self.run_note = theme.label("Switched for this run · the configuration is not changed", "caption")
        devices_heading.addWidget(self.run_note)
        self.reset_switches_button = QPushButton("Reset")
        self.reset_switches_button.setProperty("role", "ghost")
        self.reset_switches_button.setToolTip("Use the devices as the configuration says")
        self.reset_switches_button.clicked.connect(self._reset_run_switches)
        devices_heading.addWidget(self.reset_switches_button)
        details.addLayout(devices_heading)
        self._cards_layout = QVBoxLayout()
        self._cards_layout.setSpacing(6)
        details.addLayout(self._cards_layout)

        self.markers_title = theme.section_label("Markers")
        details.addWidget(self.markers_title)
        markers = QWidget()
        self.marker_chips = FlowLayout(markers)
        details.addWidget(markers)
        details.addStretch(1)
        root.addWidget(right, stretch=1)

        self._show_details(None)

    # ---- data ------------------------------------------------------------
    def set_plugin_info(self, stream_options: dict[str, list[str]],
                        schemas: dict[str, tuple[ConfigField, ...]],
                        info: dict[str, dict] | None = None) -> None:
        """Each plugin's selectable streams, settings (to list a device's streams) and
        presentation (``PluginsManager.plugin_info``: icon, description)."""
        self._stream_options = {name: list(streams) for name, streams in stream_options.items()}
        self._config_schemas = {name: tuple(schema) for name, schema in schemas.items()}
        self._plugin_info = dict(info or {})

    def set_presets(self, presets: list[RecordingPreset], selected: str | None = None) -> None:
        """Show these configurations; select ``selected`` (else the first shown)."""
        self._presets = {preset.name: preset for preset in presets}
        self._prune_run_switches()
        self.preset_list.blockSignals(True)
        self.preset_list.clear()
        for preset in presets:
            item = QListWidgetItem()
            item.setData(NAME_ROLE, preset.name)
            self.preset_list.addItem(item)
            self._show_row(item)
        self._apply_filter(self.search_edit.text(), notify=False)
        target = self._item(selected) if selected in self._presets else None
        if target is None or target.isHidden():
            target = next(iter(self._visible_items()), None)
        self.preset_list.setCurrentItem(target)
        self.preset_list.blockSignals(False)
        self._show_details(self._presets.get(self.selected_name()) if target else None)
        self._update_buttons()

    def focus_list(self) -> None:
        """Keyboard to the list: arrows choose, Enter starts."""
        self.preset_list.setFocus()

    def selected_name(self) -> str | None:
        item = self.preset_list.currentItem()
        return item.data(NAME_ROLE) if item is not None and not item.isHidden() else None

    def visible_names(self) -> list[str]:
        return [item.data(NAME_ROLE) for item in self._visible_items()]

    def _item(self, name: str) -> QListWidgetItem | None:
        for index in range(self.preset_list.count()):
            item = self.preset_list.item(index)
            if item.data(NAME_ROLE) == name:
                return item
        return None

    def _visible_items(self) -> list[QListWidgetItem]:
        items = (self.preset_list.item(index) for index in range(self.preset_list.count()))
        return [item for item in items if not item.isHidden()]

    def _show_row(self, item: QListWidgetItem) -> None:
        """(Re)build a list row from its configuration as it will start."""
        name = item.data(NAME_ROLE)
        preset = self.for_start(self._presets[name])
        row = PresetRow(preset, [self._icon_for(d.class_name) for d in preset.devices if d.enabled],
                        switched=bool(self._run_switches.get(name)))
        item.setSizeHint(row.sizeHint())
        old = self.preset_list.itemWidget(item)
        if old is not None:
            old.hide()  # deleted by Qt later; not drawn under the new row meanwhile
        self.preset_list.setItemWidget(item, row)

    def _icon_for(self, class_name: str) -> str:
        return device_icon(self._plugin_info.get(class_name, {}).get("icon", ""))

    # ---- devices switched for this run ------------------------------------------
    def for_start(self, preset: RecordingPreset) -> RecordingPreset:
        """A copy of ``preset`` with its devices switched as on its cards (for this run)."""
        switches = self._run_switches.get(preset.name, {})
        started = copy.deepcopy(preset)
        for device in started.devices:
            device.enabled = switches.get(device.device_name, device.enabled)
        return started

    def run_switches(self, name: str) -> dict[str, bool]:
        """The devices of configuration ``name`` switched for this run: name -> used."""
        return dict(self._run_switches.get(name, {}))

    def _prune_run_switches(self) -> None:
        """Forget switches of configurations or devices that are gone, or that now match."""
        for name in list(self._run_switches):
            preset = self._presets.get(name)
            saved = {device.device_name: device.enabled for device in preset.devices} if preset else {}
            switches = {device: used for device, used in self._run_switches[name].items()
                        if device in saved and saved[device] != used}
            if switches:
                self._run_switches[name] = switches
            else:
                del self._run_switches[name]

    def _on_device_switched(self, device_name: str, used: bool) -> None:
        preset = self._presets.get(self.selected_name() or "")
        if preset is None:
            return
        self._run_switches.setdefault(preset.name, {})[device_name] = used
        self._prune_run_switches()
        for card in self.device_cards:
            if card.device_name == device_name and card.used != used:
                card.set_used(used)  # an invalid configuration may name two devices alike
        self._show_switch_state(preset)
        item = self._item(preset.name)
        if item is not None:
            self._show_row(item)

    def _reset_run_switches(self) -> None:
        name = self.selected_name()
        if name and self._run_switches.pop(name, None) is not None:
            self._show_details(self._presets.get(name))
            item = self._item(name)
            if item is not None:
                self._show_row(item)

    def _show_switch_state(self, preset: RecordingPreset) -> None:
        switched = bool(self._run_switches.get(preset.name))
        self.run_note.setVisible(switched)
        self.reset_switches_button.setVisible(switched)
        self.reset_switches_button.setEnabled(not self._busy)
        used = sum(1 for device in self.for_start(preset).devices if device.enabled)
        total = len(preset.devices)
        self.devices_title.setText(f"DEVICES · {total}" if used == total else f"DEVICES · {used} OF {total} USED")

    # ---- search ------------------------------------------------------------
    def _apply_filter(self, text: str, notify: bool = True) -> None:
        """Show the configurations whose name or device names contain ``text``."""
        needle = text.strip().casefold()
        for index in range(self.preset_list.count()):
            item = self.preset_list.item(index)
            preset = self._presets.get(item.data(NAME_ROLE))
            words = [preset.name] + [d.device_name for d in preset.devices] if preset else []
            item.setHidden(bool(needle) and not any(needle in word.casefold() for word in words))
        visible = self._visible_items()
        self.no_match_label.setVisible(bool(self._presets) and not visible)
        current = self.preset_list.currentItem()
        if notify and (current is None or current.isHidden()):
            # The selection is filtered out: select the first one shown (or none).
            self.preset_list.setCurrentItem(visible[0] if visible else None)
            if not visible:
                self._show_details(None)
                self._update_buttons()

    # ---- busy ----------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy

    def set_busy(self, busy: bool) -> None:
        """While a start is running no button reacts."""
        self._busy = bool(busy)
        self._update_buttons()

    # ---- actions --------------------------------------------------------------
    def build_menu(self, name: str) -> QMenu:
        """The actions for configuration ``name`` (the ⋯ button and right-click)."""
        menu = QMenu(self)
        actions = [
            ("Edit", "pencil", self.edit_requested),
            ("Duplicate", "copy-plus", self.duplicate_requested),
            ("Delete", "trash-2", self.delete_requested),
        ]
        for text, icon_name, signal in actions:
            action = QAction(icon(icon_name), text, menu)
            action.triggered.connect(lambda _=False, s=signal: s.emit(name) if not self._busy else None)
            menu.addAction(action)
        menu.addSeparator()
        folder = QAction(icon("folder-open"), "Open output folder", menu)
        preset = self._presets.get(name)
        folder.triggered.connect(lambda: preset and self.open_folder_requested.emit(preset.output_dir))
        menu.addAction(folder)
        for action in menu.actions():
            action.setEnabled(not self._busy or action is folder)
        return menu

    def _show_more_menu(self) -> None:
        name = self.selected_name()
        if name:
            self.build_menu(name).exec(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))

    def _show_context_menu(self, position) -> None:
        item = self.preset_list.itemAt(position)
        if item is None:
            return
        self.preset_list.setCurrentItem(item)
        self.build_menu(item.data(NAME_ROLE)).exec(self.preset_list.viewport().mapToGlobal(position))

    def _open_selected_folder(self) -> None:
        preset = self._presets.get(self.selected_name() or "")
        if preset is not None:
            self.open_folder_requested.emit(preset.output_dir)

    def eventFilter(self, watched, event) -> bool:
        if (watched is self.preset_list and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            self._emit_for_selection(self.start_requested)
            return True
        return super().eventFilter(watched, event)

    def _on_current_changed(self, current: QListWidgetItem | None, _previous) -> None:
        name = current.data(NAME_ROLE) if current is not None else None
        self._show_details(self._presets.get(name) if name else None)
        self._update_buttons()
        if name:
            self.selection_changed.emit(name)

    def _emit_for_selection(self, signal) -> None:
        name = self.selected_name()
        if name and not self._busy:
            signal.emit(name)

    def _update_buttons(self) -> None:
        selected = self.selected_name() is not None
        self.add_button.setEnabled(not self._busy)
        self.edit_button.setEnabled(selected and not self._busy)
        self.more_button.setEnabled(selected and not self._busy)
        self.start_button.setEnabled(selected and not self._busy)
        for card in self.device_cards:
            card.use_switch.setEnabled(not self._busy)
        self.reset_switches_button.setEnabled(not self._busy)

    # ---- details ----------------------------------------------------------------
    def _show_details(self, preset: RecordingPreset | None) -> None:
        self.empty_label.setVisible(preset is None)
        self._details_scroll.setVisible(preset is not None)
        for card in self.device_cards:
            self._cards_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.device_cards = []
        self.marker_chips.clear()
        if preset is None:
            return
        self.name_label.setText(preset.name)
        session = last_session(preset.output_dir, preset.name)
        self.last_session_label.setText(session.summary() if session else "Not recorded yet")
        self.output_dir_label.setText(preset.output_dir)
        output_format = OUTPUT_FORMATS.get(preset.output_format, (preset.output_format,))[0]
        if preset.output_format == "hdf5" and preset.hdf5_snirf:
            output_format += " with SNIRF"
        self.output_format_label.setText(output_format)
        self.experiment_label.setText(preset.experiment_path or "None")
        switches = self._run_switches.get(preset.name, {})
        for device in preset.devices:
            streams = device_streams(
                device,
                self._stream_options.get(device.class_name, []),
                self._config_schemas.get(device.class_name, ()),
            )
            info = self._plugin_info.get(device.class_name, {})
            card = DeviceCard(device, streams, self._icon_for(device.class_name), info.get("description", ""),
                              used=switches.get(device.device_name, device.enabled))
            card.use_switch.setEnabled(not self._busy)
            card.use_toggled.connect(self._on_device_switched)
            self._cards_layout.addWidget(card)
            self.device_cards.append(card)
        self._show_switch_state(preset)
        self.markers_title.setText(f"MARKERS · {len(preset.markers)}")
        for marker in preset.markers:
            number = f'<span style="color:{theme.TOKENS.accent}; font-weight:600">{marker.number}</span>'
            self.marker_chips.addWidget(chip(f"{number}&nbsp;&nbsp;{html.escape(marker.name)}"))
        self.markers_title.setVisible(bool(preset.markers))
