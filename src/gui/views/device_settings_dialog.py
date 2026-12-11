"""The Configure popup of a device row: the streams to record and the plugin's settings.

What can be set comes from the plugin (``BaseDevice.config_schema()``): table
settings (e.g. DT9800 channels) get their own section, the others one editor
each, typed by the default, with the setting's help under it. Stored settings
the plugin doesn't declare are kept and edited by value type. The plugin checks
the values (``validate_config()``) as you type: its problems are listed in the
popup and OK stays disabled until they are solved.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.plugins.devices.config_schema import ConfigField
from src.ui_common import theme
from src.ui_common.icons import icon, set_icon

# (directory_name, class_name, settings) -> problems; see PluginsManager.validate_config.
ConfigValidator = Callable[[str, str, dict[str, Any]], list[str]]
STREAM_PROBLEM = "Tick at least one stream to record."
CHECK_DELAY_MS = 150


# ---- editors ----------------------------------------------------------------
class CompactDoubleSpinBox(QDoubleSpinBox):
    """Six decimals, shown without trailing zeros (``10``, ``0.25``)."""

    def textFromValue(self, value: float) -> str:
        text = self.locale().toString(float(value), "f", self.decimals())
        point = self.locale().decimalPoint()
        return text.rstrip("0").rstrip(point) if point in text else text


def build_value_editor(value: Any, choice_values: list[str] | None) -> QWidget:
    """A typed editor for one setting value."""
    if choice_values is not None:
        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(choice_values)
        completer = QCompleter(choice_values, combo)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        combo.setCompleter(completer)
        combo.setCurrentText(str(value))
        return combo
    # bool must be tested before int: bool is an int subclass.
    if isinstance(value, bool):
        checkbox = QCheckBox()
        checkbox.setChecked(value)
        return checkbox
    if isinstance(value, int):
        spin = QSpinBox()
        spin.setRange(-2_000_000_000, 2_000_000_000)
        spin.setValue(value)
        return spin
    if isinstance(value, float):
        double_spin = CompactDoubleSpinBox()
        double_spin.setDecimals(6)
        double_spin.setRange(-1e12, 1e12)
        double_spin.setValue(value)
        return double_spin
    if isinstance(value, str):
        return QLineEdit(value)
    # Values without a dedicated editor (list/dict/None) are edited as JSON.
    fallback = QLineEdit(json.dumps(value, ensure_ascii=True))
    fallback.setProperty("json_fallback", True)
    return fallback


def read_value_editor(editor: QWidget) -> Any:
    """The value back from its editor, keeping the type (``ValueError`` for bad JSON)."""
    if isinstance(editor, QComboBox):
        return editor.currentText()
    if isinstance(editor, QCheckBox):
        return editor.isChecked()
    if isinstance(editor, (QSpinBox, QDoubleSpinBox)):
        return editor.value()
    if editor.property("json_fallback"):
        return json.loads(editor.text())
    return editor.text()


def build_setting_editor(setting: ConfigField, value: Any) -> QWidget:
    """The editor of a declared setting, typed by its default.

    A stored value of the wrong type (e.g. from a hand-edited preset) is
    replaced by the default, so the editor always matches the setting.
    """
    if setting.type_problem(value) is not None:
        value = setting.default_value()
    editor = build_value_editor(value, list(setting.choices) or None)
    editor.setToolTip(setting.help)
    return editor


def append_table_row(table: QTableWidget, setting: ConfigField, row_values: dict) -> None:
    row = table.rowCount()
    table.insertRow(row)
    for col, column in enumerate(setting.columns):
        table.setItem(row, col, QTableWidgetItem(str(row_values.get(column.key, column.default))))


def read_table(table: QTableWidget, setting: ConfigField, strict: bool = True) -> list[dict[str, Any]]:
    """A table setting back as row dicts, typed by each column's default.

    Only the cell types are checked here; the plugin checks the values.

    Raises:
        ValueError: In strict mode, when a cell does not parse. Otherwise such
            a cell is returned as its text.
    """
    rows: list[dict[str, Any]] = []
    for row in range(table.rowCount()):
        values: dict[str, Any] = {}
        for col, column in enumerate(setting.columns):
            item = table.item(row, col)
            text = item.text().strip() if item else ""
            try:
                if isinstance(column.default, bool):
                    values[column.key] = text  # no bool columns yet: keep the text
                elif isinstance(column.default, int):
                    values[column.key] = int(text)
                elif isinstance(column.default, float):
                    values[column.key] = float(text)
                else:
                    values[column.key] = text
            except ValueError:
                if strict:
                    wanted = "a whole number" if isinstance(column.default, int) else "a number"
                    raise ValueError(f"Row {row + 1}, '{column.label}': '{text}' is not {wanted}")
                values[column.key] = text
        rows.append(values)
    return rows


def _with_help(editor: QWidget, help_text: str) -> QWidget:
    """The editor with its help under it (``field.editor`` is the editor)."""
    field = QWidget()
    layout = QVBoxLayout(field)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    layout.addWidget(editor)
    if help_text:
        hint = theme.label(help_text, "help")
        hint.setWordWrap(True)
        layout.addWidget(hint)
    field.editor = editor
    return field


# ---- the dialog ----------------------------------------------------------------
class DeviceSettingsDialog(QDialog):
    def __init__(self, parent: QWidget | None, *, device_name: str, directory_name: str, class_name: str,
                 available_streams: list[str], enabled_streams: list[str], schema: tuple[ConfigField, ...],
                 settings: dict[str, Any], validator: ConfigValidator | None):
        super().__init__(parent)
        self.setWindowTitle(f"Configure {device_name} ({class_name})" if device_name else f"Configure {class_name}")
        self.setMinimumWidth(560)
        self._directory_name, self._class_name = directory_name, class_name
        self._validator = validator
        self._problems: list[str] = []
        self._settings: dict[str, Any] = dict(settings)
        self._streams: list[str] = list(enabled_streams)
        # One reader per setting, in display order: (key, label, read()).
        self._readers: list[tuple[str, str, Callable[[], Any]]] = []
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(CHECK_DELAY_MS)
        self._check_timer.timeout.connect(self.check_now)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        title = theme.label(device_name or class_name, "dialog-title")
        layout.addWidget(title)
        layout.addWidget(theme.label(class_name, "caption"))

        self.checkboxes: list[QCheckBox] = []
        if available_streams:
            layout.addWidget(theme.section_label("Streams to record"))
            row = QHBoxLayout()
            row.setSpacing(18)
            selected = set(enabled_streams) if enabled_streams else set(available_streams)
            for stream_name in available_streams:
                checkbox = QCheckBox(stream_name)
                checkbox.setChecked(stream_name in selected)
                checkbox.toggled.connect(self._schedule_check)
                row.addWidget(checkbox)
                self.checkboxes.append(checkbox)
            row.addStretch(1)
            layout.addLayout(row)

        declared = {setting.key for setting in schema}
        for setting in schema:  # table settings (e.g. DT9800 channels) first, each its own section
            if setting.is_table:
                self.setMinimumWidth(760)
                table = self._add_table_section(layout, setting, settings.get(setting.key, setting.default_value()))
                self._readers.append(
                    (setting.key, setting.label or setting.key, lambda s=setting, t=table: read_table(t, s)))

        layout.addWidget(theme.section_label("Settings"))
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        for setting in schema:
            if setting.is_table:
                continue
            editor = build_setting_editor(setting, settings.get(setting.key, setting.default))
            self._watch(editor)
            label = QLabel(setting.label or setting.key)
            label.setToolTip(setting.help)
            form.addRow(label, _with_help(editor, setting.help))
            self._readers.append((setting.key, setting.label or setting.key, lambda e=editor: read_value_editor(e)))
        for key, value in settings.items():
            if key in declared:
                continue
            editor = build_value_editor(value, None)
            self._watch(editor)
            form.addRow(key, _with_help(editor, ""))
            self._readers.append((key, key, lambda e=editor: read_value_editor(e)))
        if form.rowCount() == 0:
            form.addRow(theme.label("No additional settings", "muted"))
        layout.addLayout(form)

        self.problems_box = QFrame()
        self.problems_box.setProperty("role", "problems")
        problems_layout = QHBoxLayout(self.problems_box)
        problems_layout.setContentsMargins(10, 8, 10, 8)
        problems_layout.setSpacing(8)
        mark = QLabel()
        mark.setPixmap(icon("circle-alert", theme.TOKENS.err).pixmap(QSize(16, 16)))
        problems_layout.addWidget(mark, alignment=Qt.AlignmentFlag.AlignTop)
        self.problems_label = QLabel()
        self.problems_label.setWordWrap(True)
        problems_layout.addWidget(self.problems_label, stretch=1)
        self.problems_box.hide()
        layout.addStretch(1)
        layout.addWidget(self.problems_box)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setProperty("role", "primary")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.check_now()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # A window does not grow for word-wrapped text by itself: fit the help lines.
        needed = self.layout().totalHeightForWidth(self.width())
        if needed > self.height():
            self.resize(self.width(), needed)

    # ---- results ----------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        return dict(self._settings)

    def streams(self) -> list[str]:
        return list(self._streams)

    def problems(self) -> list[str]:
        return list(self._problems)

    # ---- checking -----------------------------------------------------------
    def _watch(self, editor: QWidget) -> None:
        """Check again when this editor changes."""
        for name in ("textChanged", "valueChanged", "toggled", "currentTextChanged", "editTextChanged"):
            signal = getattr(editor, name, None)
            if signal is not None:
                signal.connect(self._schedule_check)

    def _schedule_check(self, *_args) -> None:
        self._check_timer.start()

    def check_now(self) -> list[str]:
        """Read every setting and ask the plugin; show the problems (OK only without)."""
        self._check_timer.stop()
        settings: dict[str, Any] = {}
        problems: list[str] = []
        for key, label, read in self._readers:
            try:
                settings[key] = read()
            except ValueError as exc:  # also json.JSONDecodeError
                problems.append(f"{label}: {exc}")
        if not problems and self._validator is not None:
            problems.extend(self._validator(self._directory_name, self._class_name, dict(settings)))
        ticked = [checkbox.text() for checkbox in self.checkboxes if checkbox.isChecked()]
        if self.checkboxes and not ticked:
            problems.append(STREAM_PROBLEM)
        self._problems = problems
        self.problems_label.setText("\n".join(problems))
        self.problems_box.setVisible(bool(problems))
        self.ok_button.setEnabled(not problems)
        if not problems:
            self._settings, self._streams = settings, ticked
        return problems

    def accept(self) -> None:
        if self.check_now():
            return  # the problems are shown; OK stays disabled
        super().accept()

    # ---- table settings ------------------------------------------------------
    def _add_table_section(self, layout: QVBoxLayout, setting: ConfigField, rows: Any) -> QTableWidget:
        layout.addWidget(theme.section_label(setting.label or setting.key))
        if setting.help:
            hint = theme.label(setting.help, "help")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        table = QTableWidget(0, len(setting.columns))
        table.setToolTip(setting.help)
        table.setHorizontalHeaderLabels([column.label for column in setting.columns])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        for row in rows if isinstance(rows, list) else []:
            append_table_row(table, setting, row if isinstance(row, dict) else {})
        table.itemChanged.connect(self._schedule_check)
        table.model().rowsInserted.connect(self._schedule_check)
        table.model().rowsRemoved.connect(self._schedule_check)

        buttons = QHBoxLayout()
        add_button = set_icon(QPushButton(f"Add {setting.row_label}"), "plus")
        remove_button = set_icon(QPushButton("Remove selected"), "trash-2")

        def add_row() -> None:
            current = read_table(table, setting, strict=False)
            append_table_row(table, setting, setting.make_row(current))

        def remove_selected() -> None:
            for row in sorted({item.row() for item in table.selectedItems()}, reverse=True):
                table.removeRow(row)

        add_button.clicked.connect(add_row)
        remove_button.clicked.connect(remove_selected)
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        layout.addWidget(table, stretch=2)
        return table
