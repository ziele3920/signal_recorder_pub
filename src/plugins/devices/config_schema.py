"""Declarative device settings for the GUI's Configure popup.

A plugin lists its constructor keyword arguments as ``ConfigField``s from
``BaseDevice.config_schema()``. The GUI renders them generically (checkbox,
number, text, searchable dropdown or table), seeds new device rows from their
defaults and asks ``BaseDevice.validate_config()`` before starting, so adding or
changing a plugin's settings never requires GUI code.

Pure data, no Qt.
"""

import copy
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class TableColumn:
    """One column of a table setting; the type of ``default`` (int, float or str) is the cell type."""

    key: str
    label: str
    default: Any


@dataclass(frozen=True)
class ConfigField:
    """One device setting, i.e. one constructor keyword argument.

    The type of ``default`` selects the editor: bool → checkbox, int / float →
    number field, str → text field (a searchable dropdown when ``choices`` is
    set), list of row dicts → table (when ``columns`` is set).
    """

    key: str
    default: Any
    label: str = ""  # shown instead of ``key`` when set
    help: str = ""  # tooltip
    # Suggested values offered in a dropdown; other text can still be typed, so
    # validate_config() must reject values the device can't accept.
    choices: tuple[str, ...] = ()
    # Table setting: one dict per row with these columns.
    columns: tuple[TableColumn, ...] = ()
    row_label: str = "row"  # table buttons read "Add <row_label>"
    # Table setting: builds the row added by the "Add" button from the current
    # rows; by default a row of the column defaults.
    new_row: Optional[Callable[[list[dict]], dict]] = None
    # Table setting whose rows each become one stream, named by this column.
    stream_name_column: str = ""

    @property
    def is_table(self) -> bool:
        return bool(self.columns)

    def default_value(self) -> Any:
        """A fresh copy of ``default``, safe to store in a preset."""
        return copy.deepcopy(self.default)

    def make_row(self, rows: list[dict]) -> dict:
        """The row a table's "Add" button appends after ``rows``."""
        if self.new_row is not None:
            return self.new_row(rows)
        return {column.key: column.default for column in self.columns}

    def type_problem(self, value: Any) -> Optional[str]:
        """Return why ``value`` has the wrong type for this setting, or None."""
        if self.is_table:
            if isinstance(value, list) and all(isinstance(row, dict) for row in value):
                return None
            return f"'{self.key}' must be a list of rows"

        expected = type(self.default)
        if expected is bool:
            ok, wanted = isinstance(value, bool), "on or off (true/false)"
        elif expected is int:
            ok, wanted = isinstance(value, int) and not isinstance(value, bool), "a whole number"
        elif expected is float:
            ok, wanted = isinstance(value, (int, float)) and not isinstance(value, bool), "a number"
        elif expected is str:
            ok, wanted = isinstance(value, str), "text"
        else:
            return None
        return None if ok else f"'{self.key}' must be {wanted}, not {value!r}"
