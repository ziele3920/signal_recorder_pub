"""The apps' look: the Graphite theme (a dark theme on Qt's Fusion style).

Shared by the recorder (``src/gui``) and the viewer (``src/viewer``); nothing
here knows either app.

Everything visual comes from one set of tokens (``GRAPHITE``): the Fusion
palette, the style sheet built from it, the fonts and the icons' colours.
Widgets don't set colours or font sizes themselves; they get a *role* or
*state* property the style sheet knows (``set_role``, ``label``):

- ``QLabel`` roles: ``title``, ``lead``, ``section`` (use ``section_label``),
  ``caption``, ``muted``, ``mono``, ``overlay``; states ``ok``, ``warn``,
  ``error``.
- ``QPushButton`` roles: ``primary``, ``danger``, ``ghost``; the flag ``large``
  (``setProperty("large", True)``; ``size`` is a built-in Qt property).
- ``QLineEdit`` state ``error``.

The plots (``SignalPlotPanel``) take their colours from ``TOKENS`` and their
labels and ticks use ``plot_font()``.
"""
from __future__ import annotations

import string
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPalette
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

ASSETS_DIR = Path(__file__).parent / "assets"
ICONS_DIR = ASSETS_DIR / "icons"
APP_ICON = ASSETS_DIR / "app_icon.svg"
# Windows groups the taskbar button by this ID instead of python.exe's (the recorder's; each app
# passes its own to set_windows_app_id).
WINDOWS_APP_ID = "SignalRecorder.App"

UI_FAMILIES = ["Segoe UI Variable Text", "Segoe UI"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas"]
BASE_POINT_SIZE = 10.0
# The plots' labels and tick numbers.
PLOT_POINT_SIZE = 8.5


@dataclass(frozen=True)
class Tokens:
    bg: str = "#0f1216"            # window
    surface: str = "#151920"       # panels, tables, header
    surface2: str = "#1b2028"      # buttons, raised items
    surface3: str = "#222832"      # hovered buttons
    input: str = "#10141a"         # text fields
    border: str = "#262c35"
    border_strong: str = "#3a434f"
    text: str = "#e4e8ee"
    muted: str = "#8a94a2"
    disabled: str = "#5b6470"
    accent: str = "#4d8dff"
    accent_hover: str = "#6a9fff"
    accent_pressed: str = "#3d78e0"
    accent_disabled: str = "#2a3f63"
    on_accent: str = "#ffffff"
    selection: str = "rgba(77, 141, 255, 0.18)"
    hover: str = "rgba(255, 255, 255, 0.04)"
    chip: str = "#232a34"
    ok: str = "#3ccf91"
    warn: str = "#f2b53c"
    err: str = "#f2585d"
    overexposed: str = "#ffffff"   # calibration quality, white as in CortiView
    ok_soft: str = "rgba(60, 207, 145, 0.13)"
    warn_soft: str = "rgba(242, 181, 60, 0.13)"
    err_soft: str = "rgba(242, 88, 93, 0.14)"
    err_border: str = "#6b3337"
    scroll: str = "#2e3540"
    scroll_hover: str = "#3d4652"
    radius: str = "6px"
    radius_lg: str = "10px"


GRAPHITE = Tokens()
TOKENS = GRAPHITE

_QSS = string.Template("""
QToolTip { background: $surface2; color: $text; border: 1px solid $border_strong; padding: 4px 6px; }
QStatusBar { background: $surface; border-top: 1px solid $border; color: $muted; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: $muted; }

/* ---- buttons ---- */
QPushButton { background: $surface2; color: $text; border: 1px solid $border; border-radius: $radius;
  padding: 5px 12px; min-height: 18px; }
QPushButton:hover { background: $surface3; border-color: $border_strong; }
QPushButton:pressed { background: $surface; }
QPushButton:focus { border-color: $accent; }
QPushButton:disabled { background: $surface; border-color: $border; color: $disabled; }
QPushButton[role="primary"] { background: $accent; border-color: $accent; color: $on_accent; font-weight: 600; }
QPushButton[role="primary"]:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton[role="primary"]:pressed { background: $accent_pressed; border-color: $accent_pressed; }
QPushButton[role="primary"]:focus { border-color: $text; }
QPushButton[role="primary"]:disabled { background: $accent_disabled; border-color: $accent_disabled; color: $muted; }
QPushButton[role="danger"] { color: $err; border-color: $err_border; }
QPushButton[role="danger"]:hover { background: $err_soft; border-color: $err; }
QPushButton[role="danger"]:focus { border-color: $err; }
QPushButton[role="danger"]:disabled { color: $disabled; border-color: $border; }
QPushButton[role="ghost"] { background: transparent; border-color: transparent; color: $muted; }
QPushButton[role="ghost"]:hover { background: $surface2; color: $text; }
QPushButton[role="ghost"]:focus { border-color: $accent; }
QPushButton[large="true"] { padding: 8px 16px; font-size: 10.5pt; }
QDialogButtonBox QPushButton, QDialog QPushButton { min-width: 72px; }

/* ---- text fields ---- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
  background: $input; color: $text; border: 1px solid $border; border-radius: $radius; padding: 4px 8px;
  selection-background-color: $accent; selection-color: $on_accent; }
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QPlainTextEdit:hover, QTextEdit:hover {
  border-color: $border_strong; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
  border-color: $accent; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {
  background: $surface; color: $disabled; }
QLineEdit[state="error"] { border-color: $err; }
QLineEdit[readOnly="true"] { background: $surface; }
QSpinBox, QDoubleSpinBox { padding-right: 20px; }
QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-origin: border; subcontrol-position: top right;
  width: 18px; border: none; background: transparent; }
QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-origin: border; subcontrol-position: bottom right;
  width: 18px; border: none; background: transparent; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url("$chevron_up"); width: 10px; height: 10px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url("$chevron_down"); width: 10px; height: 10px; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 22px; border: none; }
QComboBox::down-arrow { image: url("$chevron_down"); width: 12px; height: 12px; }
QComboBox QAbstractItemView { background: $surface2; border: 1px solid $border_strong; selection-background-color: $selection;
  selection-color: $text; outline: 0; padding: 2px; }

/* ---- checkboxes ---- */
QCheckBox { spacing: 8px; }
QCheckBox::indicator, QAbstractItemView::indicator { width: 14px; height: 14px; border: 1px solid $border_strong;
  border-radius: 4px; background: $input; }
QCheckBox::indicator:hover, QAbstractItemView::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked, QAbstractItemView::indicator:checked { background: $accent; border-color: $accent;
  image: url("$check"); }
QCheckBox::indicator:indeterminate, QAbstractItemView::indicator:indeterminate { background: $accent;
  border-color: $accent; image: url("$minus"); }
QCheckBox::indicator:disabled { background: $surface; border-color: $border; }
QCheckBox:focus { color: $text; }
QRadioButton::indicator { width: 14px; height: 14px; border: 1px solid $border_strong; border-radius: 8px; background: $input; }
QRadioButton::indicator:checked { background: $on_accent; border: 4px solid $accent; }

/* ---- lists and tables ---- */
QAbstractItemView { background: $surface; alternate-background-color: $surface2; border: 1px solid $border;
  border-radius: $radius; gridline-color: $border; selection-background-color: $selection; selection-color: $text;
  outline: 0; }
QAbstractItemView:focus { border-color: $accent; }
QAbstractItemView::item { padding: 3px 6px; }
QAbstractItemView::item:hover { background: $hover; }
QAbstractItemView::item:selected { background: $selection; color: $text; }
QHeaderView { background: transparent; border: none; }
QHeaderView::section { background: $surface; color: $muted; border: none; border-bottom: 1px solid $border;
  padding: 5px 8px; font-weight: 600; }
QHeaderView::section:vertical { border-bottom: none; border-right: 1px solid $border; padding: 0 6px; }
QTableCornerButton::section { background: $surface; border: none; }

/* ---- scroll bars ---- */
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 3px; min-height: 28px; margin: 2px; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 3px; min-width: 28px; margin: 2px; }
QScrollBar::handle:hover { background: $scroll_hover; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QScrollArea { border: none; background: transparent; }
QScrollArea#plotScroll { border: 1px solid $border; border-radius: $radius_lg; background: $surface; }

/* ---- containers ---- */
QGroupBox { background: $surface; border: 1px solid $border; border-radius: $radius_lg; margin-top: 22px;
  padding: 10px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 2px; padding: 0 0 6px 0;
  color: $muted; font-weight: 600; }
QFrame[role="panel"] { background: $surface; border: 1px solid $border; border-radius: $radius_lg; }
QTabWidget::pane { border: 1px solid $border; border-radius: $radius; background: $surface; top: -1px; }
QTabBar::tab { background: transparent; color: $muted; padding: 6px 12px; border: none;
  border-bottom: 2px solid transparent; }
QTabBar::tab:hover { color: $text; }
QTabBar::tab:selected { color: $text; border-bottom-color: $accent; }
QProgressBar { background: $surface2; border: none; border-radius: 3px; max-height: 6px; color: transparent; }
QProgressBar::chunk { background: $accent; border-radius: 3px; }
QMenu { background: $surface2; border: 1px solid $border_strong; padding: 4px; }
QMenu::item { padding: 5px 24px 5px 10px; border-radius: 4px; }
QMenu::item:selected { background: $selection; }
QMenu::separator { height: 1px; background: $border; margin: 4px 6px; }

/* ---- text roles ---- */
QLabel[role="title"] { font-size: 15pt; font-weight: 600; }
QLabel[role="lead"] { font-size: 11pt; }
QLabel[role="section"] { font-size: 8.5pt; font-weight: 600; color: $muted; }
QLabel[role="caption"] { font-size: 9pt; color: $muted; }
QLabel[role="muted"] { color: $muted; }
QLabel[role="overlay"] { color: rgba(242, 88, 93, 0.9); font-size: 30pt; font-weight: 700; background: transparent; }
QLabel[state="ok"] { color: $ok; font-weight: 600; }
QLabel[state="warn"] { color: $warn; font-weight: 600; }
QLabel[state="error"] { color: $err; font-weight: 600; }

/* ---- header bar ---- */
QFrame#headerBar { background: $surface; border: none; border-bottom: 1px solid $border; }
QLabel[role="app-name"] { font-weight: 600; }
QLabel[role="crumb"] { color: $muted; }
QLabel[role="crumb-current"] { font-weight: 600; }
QLabel[role="elapsed"] { font-size: 13pt; font-weight: 600; padding: 0 4px; }
QLabel[role="pill"] { background: $chip; color: $muted; border-radius: 10px; padding: 2px 10px; font-size: 9pt;
  font-weight: 600; }
QLabel[role="pill"][state="busy"] { background: $selection; color: $accent; }
QLabel[role="pill"][state="rec"] { background: $err_soft; color: $err; }
QLabel[role="pill"][state="rec-dim"] { background: $err_soft; color: rgba(242, 88, 93, 0.45); }
QLabel[role="pill"][state="warn"] { background: $warn_soft; color: $warn; }
QLabel[role="pill"][state="error"] { background: $err_soft; color: $err; }
QLabel[role="pill"][state="ok"] { background: $ok_soft; color: $ok; }
QFrame[role="chip"] { background: $surface2; border: 1px solid $border; border-radius: 12px; }
QFrame[role="chip"][health="slow"] { background: $warn_soft; border-color: rgba(242, 181, 60, 0.45); }
QFrame[role="chip"][health="reconnecting"] { background: $err_soft; border-color: $err_border; }
QLabel[role="dot"] { background: $ok; border-radius: 4px; }
QLabel[role="dot"][state="warn"] { background: $warn; }
QLabel[role="dot"][state="error"] { background: $err; }
QLabel[role="chip-status"] { font-size: 9pt; font-weight: 600; }

/* ---- cards, chips, lists ---- */
QFrame[role="card"] { background: $surface2; border: 1px solid $border; border-radius: $radius; }
QLabel[role="chip"] { background: $chip; color: $text; border-radius: 9px; padding: 1px 8px; font-size: 9pt; }
QLabel[role="chip"][state="off"] { background: transparent; color: $muted; border: 1px solid $border_strong; }
QLabel[role="icon-tile"] { background: $selection; border-radius: 7px; }
QLabel[role="row-title"] { font-weight: 600; }
QLabel[role="mono"] { font-family: "Cascadia Mono", Consolas, monospace; font-size: 9pt; }
QScrollArea#detailsScroll, QScrollArea#detailsScroll > QWidget > QWidget { background: transparent; }
QListWidget#presetList { background: transparent; border: none; }
QListWidget#presetList::item { padding: 0; margin: 1px 0; border-radius: $radius; }
QLabel[role="row-title"][state="off"] { color: $disabled; }

/* ---- viewer ---- */
QListWidget#sessionList { background: transparent; border: none; }
QListWidget#sessionList::item { padding: 0; margin: 1px 0; border-radius: $radius; }
QFrame[role="dropzone"] { background: transparent; border: 1px dashed $border_strong; border-radius: $radius_lg; }
QFrame[role="dropzone"][state="active"] { background: $selection; border-color: $accent; }
QListWidget#eventList { background: transparent; border: none; font-size: 9pt; }
QListWidget#eventList::item { padding: 2px 2px; }

/* ---- editor ---- */
QScrollArea#editorScroll, QScrollArea#editorScroll > QWidget > QWidget { background: transparent; }
QFrame#editorFooter { background: $surface; border: none; border-top: 1px solid $border; }
QLineEdit[role="inline"] { background: transparent; border: 1px solid transparent; padding: 1px 4px; font-weight: 600; }
QLineEdit[role="inline"]:hover { border-color: $border_strong; }
QLineEdit[role="inline"]:focus { border-color: $accent; background: $input; }
QLabel[role="badge"] { background: $selection; color: $accent; border-radius: 5px; font-weight: 700; font-size: 9pt; }
QLabel[role="kbd"] { color: $muted; border: 1px solid $border_strong; border-bottom-width: 2px; border-radius: 4px;
  padding: 0 5px; font-family: "Cascadia Mono", Consolas, monospace; font-size: 8.5pt; }
QLabel[role="help"] { color: $muted; font-size: 9pt; }
QFrame[role="problems"] { background: $err_soft; border: 1px solid $err_border; border-radius: $radius; }
QLabel[role="note"] { color: $warn; font-weight: 600; }

/* ---- calibration ---- */
QFrame[role="quality"] { background: $chip; border-radius: 9px; }
QFrame[role="quality"] QLabel { color: $muted; font-size: 9pt; font-weight: 600; background: transparent; }
QFrame[role="quality"][state="good"] { background: $ok_soft; }
QFrame[role="quality"][state="good"] QLabel { color: $ok; }
QFrame[role="quality"][state="moderate"] { background: $warn_soft; }
QFrame[role="quality"][state="moderate"] QLabel { color: $warn; }
QFrame[role="quality"][state="bad"] { background: $err_soft; }
QFrame[role="quality"][state="bad"] QLabel { color: $err; }
QFrame[role="quality"][state="overexposed"] { background: rgba(255, 255, 255, 0.12); }
QFrame[role="quality"][state="overexposed"] QLabel { color: $overexposed; }

/* ---- recording ---- */
QPushButton[role="tile"] { text-align: left; padding: 0; background: $surface2; min-height: 30px; }
QPushButton[role="tile"]:hover { background: $surface3; border-color: $border_strong; }
QPushButton[role="tile"][flash="true"] { background: $selection; border-color: $accent; }
QPushButton[role="segment"] { border-radius: 0; padding: 4px 0; min-height: 18px; }
QPushButton[role="segment"][position="first"] { border-top-left-radius: $radius; border-bottom-left-radius: $radius; }
QPushButton[role="segment"][position="last"] { border-top-right-radius: $radius; border-bottom-right-radius: $radius; }
QPushButton[role="segment"][position="single"] { border-radius: $radius; padding: 4px 10px; }
QPushButton[role="segment"]:checked { background: $accent; border-color: $accent; color: $on_accent; font-weight: 600; }
QPushButton[role="segment"]:checked:disabled { background: $accent_disabled; border-color: $accent_disabled; color: $muted; }
QFrame[role="banner"] { background: $warn_soft; border: 1px solid rgba(242, 181, 60, 0.45); border-radius: $radius; }
QFrame[role="banner"][state="error"] { background: $err_soft; border-color: $err_border; }
QListWidget#recentList { background: transparent; border: none; font-size: 9pt; color: $muted; }
QListWidget#recentList::item { padding: 1px 2px; }

/* ---- toasts and dialogs ---- */
QFrame[role="toast"] { background: $surface2; border: 1px solid $border_strong; border-radius: $radius_lg; }
QLabel[role="toast-title"] { font-weight: 600; }
QLabel[role="dialog-title"] { font-size: 12pt; font-weight: 600; }
QLabel[role="dialog-icon"] { background: $selection; border-radius: 20px; }
QLabel[role="dialog-icon"][state="warn"] { background: $warn_soft; }
QLabel[role="dialog-icon"][state="error"] { background: $err_soft; }
QPlainTextEdit[role="details"] { background: $input; color: $muted; }
""")


def tinted_svg(name: str, color: str) -> bytes:
    """The SVG of icon ``name`` drawn in ``color``."""
    svg = (ICONS_DIR / f"{name}.svg").read_text(encoding="utf-8")
    return svg.replace("currentColor", color).encode("utf-8")


def _qss_icon(name: str, color: str) -> str:
    """A tinted copy of an icon on disk, for ``url()`` in the style sheet."""
    folder = Path(tempfile.gettempdir()) / "signal_recorder_theme"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{color.lstrip('#')}.svg"
    data = tinted_svg(name, color)
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)
    return path.as_posix()


def build_stylesheet(tokens: Tokens = TOKENS) -> str:
    values = dict(vars(tokens))
    values.update(
        check=_qss_icon("check", tokens.on_accent),
        minus=_qss_icon("minus", tokens.on_accent),
        chevron_down=_qss_icon("chevron-down", tokens.muted),
        chevron_up=_qss_icon("chevron-up", tokens.muted),
    )
    return _QSS.substitute(values)


def build_palette(tokens: Tokens = TOKENS) -> QPalette:
    palette = QPalette()
    role = QPalette.ColorRole
    colors = {
        role.Window: tokens.bg,
        role.WindowText: tokens.text,
        role.Base: tokens.input,
        role.AlternateBase: tokens.surface2,
        role.ToolTipBase: tokens.surface2,
        role.ToolTipText: tokens.text,
        role.PlaceholderText: tokens.muted,
        role.Text: tokens.text,
        role.Button: tokens.surface2,
        role.ButtonText: tokens.text,
        role.BrightText: tokens.err,
        role.Highlight: tokens.accent,
        role.HighlightedText: tokens.on_accent,
        role.Link: tokens.accent,
        role.LinkVisited: tokens.accent,
        role.Light: tokens.border_strong,
        role.Midlight: tokens.border,
        role.Mid: tokens.border,
        role.Dark: tokens.bg,
        role.Shadow: "#000000",
    }
    for color_role, value in colors.items():
        palette.setColor(color_role, QColor(value))
    disabled = QPalette.ColorGroup.Disabled
    for color_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(disabled, color_role, QColor(tokens.disabled))
    return palette


def ui_font(point_size: float = BASE_POINT_SIZE) -> QFont:
    font = QFont()
    font.setFamilies(UI_FAMILIES)
    font.setPointSizeF(point_size)
    return font


def mono_font(point_size: float = 9.5) -> QFont:
    font = QFont()
    font.setFamilies(MONO_FAMILIES)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSizeF(point_size)
    return font


def plot_font() -> QFont:
    """The plots' labels (name, value) and tick numbers: the UI font, small."""
    return ui_font(PLOT_POINT_SIZE)


def tabular(widget: QWidget) -> QWidget:
    """Digits of equal width, so times, percentages and counts don't jitter."""
    font = widget.font()
    font.setFeature(QFont.Tag("tnum"), 1)
    widget.setFont(font)
    return widget


def set_role(widget: QWidget, role: str | None = None, *, state: str | None = None) -> QWidget:
    """Give ``widget`` a style role and/or state, and restyle it."""
    if role is not None:
        widget.setProperty("role", role)
    widget.setProperty("state", state or "")
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    return widget


def label(text: str = "", role: str | None = None) -> QLabel:
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    return widget


def section_label(text: str) -> QLabel:
    """A small upper-case section heading."""
    widget = label(text.upper(), "section")
    font = widget.font()
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 108)
    widget.setFont(font)
    return widget


def set_windows_app_id(app_id: str = WINDOWS_APP_ID) -> None:
    """Give the app its own taskbar button and icon on Windows (call before any window)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except (AttributeError, OSError):
        pass


def apply_theme(app: QApplication, window_icon: Path = APP_ICON) -> None:
    """Apply the Graphite look to the whole app (``window_icon``: the app's own icon)."""
    app.setStyle("Fusion")
    # A dark window frame (title bar) to match; Qt 6.8+.
    hints = QGuiApplication.styleHints()
    if hasattr(hints, "setColorScheme"):
        hints.setColorScheme(Qt.ColorScheme.Dark)
    app.setPalette(build_palette())
    app.setFont(ui_font())
    app.setStyleSheet(build_stylesheet())
    app.setWindowIcon(QIcon(str(window_icon)))
