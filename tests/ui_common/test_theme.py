"""The Graphite theme, the icons and the app icon (F6 stage 1), shared by the recorder and the viewer."""
import re
from pathlib import Path

import pytest
from PyQt6.QtCore import QSize, QtMsgType, Qt, qInstallMessageHandler
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QIcon
from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox, QLabel, QPushButton, QSpinBox, QTableWidget

from src.ui_common import theme
from src.ui_common.icons import icon, icon_names, set_icon

# Every package with widgets: the shared look and the apps (src/viewer once it exists).
GUI_DIRS = [path for path in (Path("src/ui_common"), Path("src/gui"), Path("src/viewer")) if path.is_dir()]


def _gui_files():
    return [path for folder in GUI_DIRS for path in folder.rglob("*.py")]


@pytest.fixture
def themed_app(qapp):
    """The theme applied to the test app, and everything it changed restored after."""
    saved = (qapp.style().name(), QApplication.palette(), QApplication.font(), qapp.styleSheet(), qapp.windowIcon())
    hints = QGuiApplication.styleHints()
    saved_scheme = hints.colorScheme()
    # Record what apply_theme asks for (the offscreen platform has no window
    # frame, so its colour scheme stays Unknown; style().name() is empty under a
    # style sheet).
    styles, schemes = [], []
    set_style, set_scheme = qapp.setStyle, hints.setColorScheme
    qapp.setStyle = lambda name: (styles.append(name), set_style(name))[1]
    hints.setColorScheme = lambda scheme: (schemes.append(scheme), set_scheme(scheme))[1]
    try:
        theme.apply_theme(qapp)
    finally:
        del qapp.setStyle
        del hints.setColorScheme
    qapp.styles_set, qapp.schemes_set = styles, schemes
    yield qapp
    style, palette, font, sheet, window_icon = saved
    qapp.setStyleSheet(sheet)
    qapp.setStyle(style)
    qapp.setPalette(palette)
    qapp.setFont(font)
    qapp.setWindowIcon(window_icon)
    hints.setColorScheme(saved_scheme if saved_scheme != Qt.ColorScheme.Dark else Qt.ColorScheme.Unknown)


def test_the_style_sheet_is_complete_and_parses(themed_app, qtbot):
    sheet = theme.build_stylesheet()
    assert "$" not in sheet  # every token was filled in
    for name in ("check", "minus", "chevron-down", "chevron-up"):
        assert f"{name}-" in sheet  # tinted copies on disk for url()

    problems = []

    def handler(kind, _context, message):
        if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg) and "style" in message.lower():
            problems.append(message)

    previous = qInstallMessageHandler(handler)
    try:
        themed_app.setStyleSheet(sheet)
        for widget in (QPushButton("x"), QCheckBox("x"), QComboBox(), QSpinBox(), QTableWidget(2, 2), QLabel("x")):
            qtbot.addWidget(widget)
            widget.show()
        themed_app.processEvents()
    finally:
        qInstallMessageHandler(previous)
    assert problems == []


def test_apply_theme_sets_fusion_palette_font_dark_frame_and_icon(themed_app):
    assert themed_app.styles_set == ["Fusion"]
    assert QApplication.palette().color(theme.QPalette.ColorRole.Window) == QColor(theme.TOKENS.bg)
    assert QApplication.palette().color(theme.QPalette.ColorRole.Highlight) == QColor(theme.TOKENS.accent)
    assert QApplication.font().pointSizeF() == theme.BASE_POINT_SIZE
    assert QApplication.font().families()[:1] == theme.UI_FAMILIES[:1]
    assert themed_app.schemes_set == [Qt.ColorScheme.Dark]  # dark title bar
    assert not themed_app.windowIcon().isNull()


def test_the_app_icon_draws():
    pixmap = QIcon(str(theme.APP_ICON)).pixmap(32, 32)
    assert not pixmap.isNull()
    assert pixmap.toImage().pixelColor(16, 4).alpha() > 0


def _used_icon_names() -> set[str]:
    """Lower-case names quoted on the lines that call set_icon() or icon()."""
    call = re.compile(r"\b(set_icon|icon)\(")
    quoted = re.compile(r"""["']([a-z0-9]+(?:-[a-z0-9]+)*)["']""")
    names: set[str] = set()
    for path in _gui_files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if call.search(line) and not line.lstrip().startswith("def "):
                names.update(quoted.findall(line))
    return names


def test_every_icon_the_gui_uses_is_shipped_with_the_licence():
    used = _used_icon_names()
    assert {"play", "pause", "square", "plus", "trash-2", "settings"} <= used  # the scan works
    assert used <= set(icon_names())
    assert (theme.ICONS_DIR / "LICENSE").read_text(encoding="utf-8").startswith("ISC License")


@pytest.mark.parametrize("name", ["play", "settings", "battery-full"])
def test_icons_draw_tinted_and_dim_when_disabled(qapp, name):
    image = icon(name, "#ff0000").pixmap(48, 48).toImage()
    painted = [image.pixelColor(x, y) for x in range(48) for y in range(48) if image.pixelColor(x, y).alpha() > 200]
    assert painted and all(c.red() > 200 and c.green() < 60 and c.blue() < 60 for c in painted)

    disabled = icon(name, "#ff0000").pixmap(48, 48, QIcon.Mode.Disabled).toImage()
    dim = [disabled.pixelColor(x, y) for x in range(48) for y in range(48) if disabled.pixelColor(x, y).alpha() > 200]
    want = QColor(theme.TOKENS.disabled)
    assert dim and all(  # antialiasing may round a channel by a step
        max(abs(c.red() - want.red()), abs(c.green() - want.green()), abs(c.blue() - want.blue())) <= 2
        for c in dim
    )


def test_icons_are_sharp_on_scaled_displays(qapp):
    """At 200 % a 16 px icon is drawn from the SVG at 32 physical pixels."""
    pixmap = icon("play").pixmap(QSize(16, 16), 2.0)
    assert (pixmap.width(), pixmap.height()) == (32, 32)
    assert pixmap.devicePixelRatio() == 2.0


def test_an_unknown_icon_is_an_error():
    with pytest.raises(ValueError, match="No icon named"):
        icon("no-such-icon")


def test_set_icon_follows_the_button_role(qtbot):
    primary = QPushButton("Start")
    primary.setProperty("role", "primary")
    plain = QPushButton("Add")
    for button in (primary, plain):
        qtbot.addWidget(button)
    set_icon(primary, "play")
    set_icon(plain, "plus")

    def color_of(button):
        image = button.icon().pixmap(32, 32).toImage()
        return next(image.pixelColor(x, y).name() for x in range(32) for y in range(32) if image.pixelColor(x, y).alpha() > 200)

    assert color_of(primary) == QColor(theme.TOKENS.on_accent).name()
    assert color_of(plain) == QColor(theme.TOKENS.text).name()
    assert plain.iconSize().width() == 16


def test_text_helpers(qtbot):
    title = theme.label("Configurations", "title")
    section = theme.section_label("Devices")
    number = theme.tabular(QLabel("00:12:47"))
    assert title.property("role") == "title"
    assert section.text() == "DEVICES" and section.property("role") == "section"
    assert number.font().featureValue(QFont.Tag("tnum")) == 1

    error = theme.set_role(QLabel("Reconnecting"), state="error")
    assert error.property("state") == "error"
    theme.set_role(error)  # back to no state
    assert error.property("state") == ""


def test_views_take_their_look_from_the_theme_only():
    """Colours and font sizes live in theme.py; widgets only get roles and states."""
    offenders = [
        str(path) for path in _gui_files()
        if path.name != "theme.py" and "setStyleSheet(" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_windows_app_id_never_fails():
    theme.set_windows_app_id()  # its own taskbar button on Windows, nothing elsewhere
    theme.set_windows_app_id("SignalViewer.App")  # each app its own


def test_apply_theme_takes_the_apps_own_icon(qapp, tmp_path):
    saved = qapp.windowIcon()
    other = tmp_path / "other.svg"
    other.write_text(theme.APP_ICON.read_text(encoding="utf-8"), encoding="utf-8")
    try:
        theme.apply_theme(qapp, window_icon=other)
        assert not qapp.windowIcon().isNull()
    finally:
        qapp.setWindowIcon(saved)


def test_large_buttons_are_larger(qtbot, themed_app):
    """A dynamic property must not reuse a Qt property name ("size" is QWidget.size)."""
    plain, large = QPushButton("Start"), QPushButton("Start")
    large.setProperty("large", True)
    for button in (plain, large):
        qtbot.addWidget(button)
        button.ensurePolished()
    assert large.sizeHint().height() > plain.sizeHint().height()
