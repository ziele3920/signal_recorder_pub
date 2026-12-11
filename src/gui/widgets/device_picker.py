"""Add device: pick a plugin from a searchable list with what each one records."""
from __future__ import annotations

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.ui_common import theme
from src.ui_common.icons import device_icon, icon
from src.ui_common.widgets.chips import chip, icon_tile

PLUGIN_ROLE = Qt.ItemDataRole.UserRole


class PluginRow(QWidget):
    def __init__(self, plugin: dict, info: dict):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)
        layout.addWidget(icon_tile(device_icon(info.get("icon", ""))))
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.name_label = theme.label(plugin["class_name"], "row-title")
        self.description_label = theme.label(info.get("description", ""), "caption")
        self.description_label.setWordWrap(True)
        texts.addWidget(self.name_label)
        texts.addWidget(self.description_label)
        layout.addLayout(texts, stretch=1)
        self.tag = "simulator" if info.get("simulator") else "hardware"
        layout.addWidget(chip(self.tag, None if info.get("simulator") else "off"), alignment=Qt.AlignmentFlag.AlignTop)


class DevicePickerDialog(QDialog):
    """``plugins`` as from ``PluginsManager.get_available_device_plugins()``; ``info`` by class name."""

    def __init__(self, parent, plugins: list[dict], info: dict[str, dict]):
        super().__init__(parent)
        self.setWindowTitle("Add device")
        self.setMinimumSize(560, 460)
        self._info = info
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(10)
        layout.addWidget(theme.label("Add device", "dialog-title"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search device types")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.addAction(icon("search", theme.TOKENS.muted), QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.textChanged.connect(self._apply_filter)
        self.search_edit.installEventFilter(self)
        layout.addWidget(self.search_edit)

        self.plugin_list = QListWidget()
        self.plugin_list.setObjectName("presetList")  # same look as the configurations list
        for plugin in plugins:
            item = QListWidgetItem()
            item.setData(PLUGIN_ROLE, plugin)
            row = PluginRow(plugin, info.get(plugin["class_name"], {}))
            item.setSizeHint(row.sizeHint())
            self.plugin_list.addItem(item)
            self.plugin_list.setItemWidget(item, row)
        self.plugin_list.itemDoubleClicked.connect(lambda _item: self.accept())
        self.plugin_list.currentItemChanged.connect(lambda *_: self._update_ok())
        layout.addWidget(self.plugin_list, stretch=1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.add_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.add_button.setText("Add")
        self.add_button.setProperty("role", "primary")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        if self.plugin_list.count():
            self.plugin_list.setCurrentRow(0)
        self._update_ok()
        self.search_edit.setFocus()

    def selected_plugin(self) -> dict | None:
        item = self.plugin_list.currentItem()
        return item.data(PLUGIN_ROLE) if item is not None and not item.isHidden() else None

    def visible_names(self) -> list[str]:
        items = (self.plugin_list.item(i) for i in range(self.plugin_list.count()))
        return [item.data(PLUGIN_ROLE)["class_name"] for item in items if not item.isHidden()]

    def accept(self) -> None:
        if self.selected_plugin() is not None:
            super().accept()

    def _apply_filter(self, text: str) -> None:
        """By type name or description, ignoring case; the first match is selected."""
        needle = text.strip().casefold()
        first = None
        for index in range(self.plugin_list.count()):
            item = self.plugin_list.item(index)
            plugin = item.data(PLUGIN_ROLE)
            words = f"{plugin['class_name']} {self._info.get(plugin['class_name'], {}).get('description', '')}"
            item.setHidden(bool(needle) and needle not in words.casefold())
            if first is None and not item.isHidden():
                first = item
        current = self.plugin_list.currentItem()
        if current is None or current.isHidden():
            self.plugin_list.setCurrentItem(first)
        self._update_ok()

    def _update_ok(self) -> None:
        self.add_button.setEnabled(self.selected_plugin() is not None)

    def eventFilter(self, watched, event) -> bool:
        # Up/Down in the search field move through the list; Enter adds.
        if watched is self.search_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                visible = [i for i in range(self.plugin_list.count()) if not self.plugin_list.item(i).isHidden()]
                if visible:
                    row = self.plugin_list.currentRow()
                    position = visible.index(row) if row in visible else -1
                    step = 1 if event.key() == Qt.Key.Key_Down else -1
                    self.plugin_list.setCurrentRow(visible[max(0, min(len(visible) - 1, position + step))])
                return True
        return super().eventFilter(watched, event)


def choose_plugin(parent, plugins: list[dict], info: dict[str, dict]) -> dict | None:
    """The plugin the user picked, or None if cancelled."""
    dialog = DevicePickerDialog(parent, plugins, info)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.selected_plugin()
    return None
