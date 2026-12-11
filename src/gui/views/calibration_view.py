import html
import time
from collections import Counter

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtSvgWidgets import QSvgWidget
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.gui.widgets.session_progress import Spinner, format_duration
from src.ui_common import theme
from src.ui_common.icons import icon, set_icon
from src.ui_common.widgets.chips import icon_tile

# The classes of a report's "Quality" column (CortiView's channel map), in the order shown,
# with their colour token and icon.
QUALITY_CLASSES = {
    "good": ("ok", "check"),
    "moderate": ("warn", "triangle-alert"),
    "bad": ("err", "x"),
    "overexposed": ("overexposed", "circle-alert"),  # white, as CortiView draws it
}
QUALITY_COLORS = {name: QColor(getattr(theme.TOKENS, token)) for name, (token, _) in QUALITY_CLASSES.items()}


def quality_counts(report: dict) -> Counter:
    """How many channels of a report are in each Quality class (none: no Quality column)."""
    columns = report.get("columns", [])
    if "Quality" not in columns:
        return Counter()
    index = columns.index("Quality")
    return Counter(str(row[index]) for row in report.get("rows", []) if index < len(row))


def quality_pill(value: str) -> QFrame:
    """A Quality cell: icon and text on the class's soft colour (not by colour alone)."""
    token, icon_name = QUALITY_CLASSES.get(value, ("muted", "info"))
    pill = QFrame()
    pill.setProperty("role", "quality")
    pill.setProperty("state", value if value in QUALITY_CLASSES else "")
    pill.setToolTip(f"Quality: {value}")
    layout = QHBoxLayout(pill)
    layout.setContentsMargins(7, 1, 9, 1)
    layout.setSpacing(4)
    mark = QLabel()
    mark.setPixmap(icon(icon_name, getattr(theme.TOKENS, token)).pixmap(QSize(11, 11)))
    pill.text_label = QLabel(value)
    layout.addWidget(mark)
    layout.addWidget(pill.text_label)
    return pill


class QualityBar(QWidget):
    """A bar split by how many channels are in each Quality class."""

    def __init__(self, counts: Counter, parent=None):
        super().__init__(parent)
        self.counts = counts
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def segments(self) -> list[tuple[str, int]]:
        known = [(name, self.counts[name]) for name in QUALITY_CLASSES if self.counts[name]]
        other = sum(n for name, n in self.counts.items() if name not in QUALITY_CLASSES)
        return known + ([("other", other)] if other else [])

    def paintEvent(self, event) -> None:
        total = sum(n for _, n in self.segments())
        if not total:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        x, gap, width = 0.0, 2.0, float(self.width())
        usable = width - gap * (len(self.segments()) - 1)
        for name, count in self.segments():
            part = usable * count / total
            painter.setBrush(QUALITY_COLORS.get(name, QColor(theme.TOKENS.muted)))
            painter.drawRoundedRect(QRectF(x, 0, part, self.height()), 3, 3)
            x += part + gap


def quality_legend(counts: Counter) -> str:
    """E.g. ``24 good · 6 moderate · 2 bad`` with coloured dots (rich text)."""
    parts = []
    for name in list(QUALITY_CLASSES) + sorted(set(counts) - set(QUALITY_CLASSES)):
        if counts[name]:
            color = QUALITY_COLORS.get(name, QColor(theme.TOKENS.muted)).name()
            parts.append(f'<span style="color:{color}">●</span>&nbsp;{counts[name]} {html.escape(name)}')
    return " &nbsp;·&nbsp; ".join(parts)


class CalibrationCard(QFrame):
    """A device on the calibration screen: what it is doing, how long it took, its result."""

    RESULT_TEXT = {"waiting": "Waiting", "calibrating": "Calibrating…", "passed": "Passed",
                   "failed": "Failed", "ready": "Ready"}

    def __init__(self, name: str, icon_name: str, needs_calibration: bool):
        super().__init__()
        self.setProperty("role", "panel")
        self.name = name
        self.needs_calibration = needs_calibration
        self.result = "waiting" if needs_calibration else "ready"
        self._started_at: float | None = None
        self._ended_at: float | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)
        layout.addWidget(icon_tile(icon_name))
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(theme.label(name, "row-title"))
        self.detail_label = theme.label("", "caption")
        self.detail_label.setWordWrap(True)
        texts.addWidget(self.detail_label)
        layout.addLayout(texts, stretch=1)
        self.spinner = Spinner()
        layout.addWidget(self.spinner)
        self.mark = QLabel()
        self.mark.setFixedSize(16, 16)
        layout.addWidget(self.mark)
        self.result_label = theme.label("", "row-title")
        layout.addWidget(self.result_label)
        self._show()

    def start(self, now: float) -> None:
        self.result, self._started_at, self._ended_at = "calibrating", now, None
        self._show(now)

    def finish(self, passed: bool, reason: str = "", now: float | None = None) -> None:
        if not self.needs_calibration:
            return
        self.result = "passed" if passed else "failed"
        if self._started_at is not None and self._ended_at is None:
            self._ended_at = now if now is not None else time.monotonic()
        self._reason = reason
        self._show()

    def tick(self, now: float) -> None:
        if self.result == "calibrating":
            self._show(now)

    def _show(self, now: float | None = None) -> None:
        tokens = theme.TOKENS
        self.spinner.setVisible(self.result == "calibrating")
        self.mark.setVisible(self.result != "calibrating")
        mark, color, state = {
            "waiting": ("clock", tokens.muted, ""),
            "calibrating": ("clock", tokens.muted, ""),
            "passed": ("check", tokens.ok, "ok"),
            "failed": ("circle-x", tokens.err, "error"),
            "ready": ("check", tokens.muted, ""),
        }[self.result]
        self.mark.setPixmap(icon(mark, color).pixmap(QSize(16, 16)))
        self.result_label.setText(self.RESULT_TEXT[self.result])
        theme.set_role(self.result_label, "row-title" if state else "muted", state=state)
        if self.result == "ready":
            detail = "No calibration needed"
        elif self.result == "waiting":
            detail = "Waiting for calibration"
        elif self.result == "calibrating":
            detail = f"Calibrating · {format_duration((now or time.monotonic()) - self._started_at)}"
        else:
            took = (f"took {format_duration(self._ended_at - self._started_at)}"
                    if self._started_at is not None and self._ended_at is not None else "")
            reason = getattr(self, "_reason", "") if self.result == "failed" else ""
            detail = " · ".join(part for part in (took, reason) if part)
        self.detail_label.setText(detail)


class CalibrationView(QWidget):
    """Screen 3: calibration progress and results.

    Left: what is happening, one card per device (waiting, calibrating with its
    time, passed, failed with the reason, or no calibration needed), each
    device's report (a tab each: summary, a bar of the channels' quality,
    the table with quality pills) and the buttons. Right: the selected
    report's picture (e.g. a channel map), in a card.
    """

    back_requested = pyqtSignal()
    retry_requested = pyqtSignal()
    start_recording_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cards: dict[str, CalibrationCard] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(10)
        root.addLayout(left, stretch=2)

        self.status_label = theme.label("Waiting for calibration", "lead")
        self.status_label.setWordWrap(True)
        left.addWidget(self.status_label)

        # Moving bar while calibrating, so it is clearly not stuck.
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)  # no known end: the bar keeps moving
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        left.addWidget(self.progress_bar)
        self._started_at = 0.0
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick)

        self._cards_box = QWidget()
        self._cards_grid = QGridLayout(self._cards_box)
        self._cards_grid.setContentsMargins(0, 0, 0, 0)
        self._cards_grid.setSpacing(8)
        left.addWidget(self._cards_box)

        # Per-channel details, one tab per device that provides a calibration report.
        self.channel_group = QFrame()
        self.channel_group.setProperty("role", "panel")
        channel_layout = QVBoxLayout(self.channel_group)
        channel_layout.setContentsMargins(12, 10, 12, 12)
        channel_layout.addWidget(theme.section_label("Channel results"))
        self.channel_tabs = QTabWidget()
        self.channel_tabs.currentChanged.connect(self._show_picture)
        channel_layout.addWidget(self.channel_tabs)
        self.channel_group.setVisible(False)
        left.addWidget(self.channel_group, stretch=1)
        left.addStretch(0)

        action_row = QHBoxLayout()
        self.back_button = set_icon(QPushButton("Back"), "arrow-left")
        self.back_button.clicked.connect(self.back_requested.emit)
        self.retry_button = set_icon(QPushButton("Retry calibration"), "refresh-cw")
        self.retry_button.clicked.connect(self.retry_requested.emit)
        self.start_button = QPushButton("Start recording")
        self.start_button.setProperty("role", "primary")
        set_icon(self.start_button, "play")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_recording_requested.emit)
        action_row.addWidget(self.back_button)
        action_row.addStretch(1)
        action_row.addWidget(self.retry_button)
        action_row.addWidget(self.start_button)
        left.addLayout(action_row)

        # Right column: the selected device's picture over the full height, in a card.
        self._pictures: list = []  # one optional SVG per report tab
        self.picture_card = QFrame()
        self.picture_card.setProperty("role", "panel")
        picture_layout = QVBoxLayout(self.picture_card)
        picture_layout.setContentsMargins(12, 10, 12, 12)
        self.picture_title = theme.section_label("Channel map")
        picture_layout.addWidget(self.picture_title)
        self.picture = QSvgWidget()
        picture_layout.addWidget(self.picture, stretch=1)
        self.picture_card.setVisible(False)
        root.addWidget(self.picture_card, stretch=3)

    # ---- devices -------------------------------------------------------------
    def set_pending_devices(self, device_names: list[str], ready: list[str] = (),
                            icons: dict[str, str] | None = None) -> None:
        """The devices to calibrate (``device_names``) and the others (``ready``), as cards."""
        for card in self.cards.values():
            self._cards_grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = {}
        icons = icons or {}
        for index, (name, needs) in enumerate([(n, True) for n in device_names] + [(n, False) for n in ready]):
            card = CalibrationCard(name, icons.get(name, "activity"), needs)
            self._cards_grid.addWidget(card, index // 2, index % 2)
            self.cards[name] = card

        if device_names:
            self.status_label.setText(f"Calibration is required for: {', '.join(device_names)}")
        else:
            self.status_label.setText("No device needs calibration.")

        self.set_channel_reports({})
        self.start_button.setEnabled(False)

    def device_step(self, name: str, status: str) -> None:
        """A device's calibration started (``started``) or ended (``done`` / ``failed``)."""
        card = self.cards.get(name)
        if card is None:
            return
        now = time.monotonic()
        if status == "started":
            card.start(now)
        elif status in ("done", "failed"):
            card.finish(status == "done", now=now)

    def set_in_progress(self, in_progress: bool) -> None:
        self.progress_bar.setVisible(in_progress)
        # A running calibration cannot be interrupted, so Back waits for it too.
        self.back_button.setEnabled(not in_progress)
        self.retry_button.setEnabled(not in_progress)
        if in_progress:
            self.start_button.setEnabled(False)
            self._started_at = time.monotonic()
            self._tick()
            self._elapsed_timer.start()
        else:
            self._elapsed_timer.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        seconds = int(now - self._started_at)
        self.status_label.setText(f"Calibration in progress, please wait… {seconds} s")
        for card in self.cards.values():
            card.tick(now)

    def set_results(self, results: dict[str, bool], reasons: dict[str, str] | None = None) -> None:
        """Each calibrated device passed or failed (``reasons``: why, by device)."""
        reasons = reasons or {}
        for name, passed in results.items():
            card = self.cards.get(name)
            if card is not None:
                card.finish(bool(passed), "" if passed else reasons.get(name, ""))

        all_ok = bool(results) and all(results.values())
        self.start_button.setEnabled(all_ok)
        self.retry_button.setEnabled(True)
        if all_ok:
            self.status_label.setText("Calibration successful. You can now start recording.")
        else:
            self.status_label.setText("Calibration finished with errors. Retry calibration.")

    # ---- reports ----------------------------------------------------------------
    def set_channel_reports(self, reports: dict[str, dict]) -> None:
        """Show each device's calibration report in a tab.

        A report is {summary, columns, rows} plus an optional picture_svg
        (e.g. a channel map), shown on the right while its tab is selected.
        """
        while self.channel_tabs.count():
            self.channel_tabs.widget(0).deleteLater()
            self.channel_tabs.removeTab(0)

        self._pictures = [report.get("picture_svg") for report in reports.values()]
        for device_name, report in reports.items():
            self.channel_tabs.addTab(self._build_report_tab(report), device_name)
        self.channel_group.setVisible(bool(reports))
        self._show_picture(self.channel_tabs.currentIndex())

    def _show_picture(self, tab_index: int) -> None:
        """Show the picture of the selected device's report, if it has one."""
        svg = self._pictures[tab_index] if 0 <= tab_index < len(self._pictures) else None
        if svg:
            self.picture.load(QByteArray(svg.encode()))
            self.picture.renderer().setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.picture_title.setText(f"CHANNEL MAP · {self.channel_tabs.tabText(tab_index).upper()}")
        self.picture_card.setVisible(bool(svg))

    @staticmethod
    def _build_report_tab(report: dict) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 10, 8, 8)
        layout.setSpacing(8)

        summary = QLabel(report.get("summary", ""))
        summary.setWordWrap(True)
        layout.addWidget(summary)

        counts = quality_counts(report)
        tab.quality_bar = None
        if counts:
            tab.quality_bar = QualityBar(counts)
            layout.addWidget(tab.quality_bar)
            legend = theme.label(quality_legend(counts), "caption")
            layout.addWidget(legend)
            tab.legend = legend

        columns = report.get("columns", [])
        rows = report.get("rows", [])
        table = QTableWidget(len(rows), len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        quality = columns.index("Quality") if "Quality" in columns else -1
        for row_index, row in enumerate(rows):
            for column_index, value in enumerate(row):
                item = QTableWidgetItem(str(value))
                table.setItem(row_index, column_index, item)
                if column_index == quality:
                    # The pill shows the value; the item keeps it (copying, sorting, tests).
                    item.setForeground(QColor(0, 0, 0, 0))
                    holder = QWidget()
                    holder_layout = QHBoxLayout(holder)
                    holder_layout.setContentsMargins(6, 2, 6, 2)
                    holder_layout.addWidget(quality_pill(str(value)))
                    holder_layout.addStretch(1)
                    table.setCellWidget(row_index, column_index, holder)
        tab.table = table
        layout.addWidget(table)
        return tab
