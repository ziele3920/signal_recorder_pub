"""The calibration screen: a card per device, and each report's quality bar and pills."""

import pytest

from src.gui.views.calibration_view import CalibrationView, QualityBar, quality_counts, quality_legend

REPORT = {
    "summary": "Calibrated. 4 channels: 2 good, 1 moderate, 1 bad",
    "columns": ["Channel", "DC", "PWM", "Signal", "Raw", "Quality"],
    "rows": [
        ["S1-D1", 0.41, 38, 0.86, 1.2, "good"],
        ["S1-D2", 0.37, 42, 0.81, 1.1, "good"],
        ["S2-D2", 0.22, 61, 0.54, 0.9, "moderate"],
        ["S3-D4", 0.06, 97, 0.12, 0.2, "bad"],
    ],
    "picture_svg": '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>',
}


@pytest.fixture
def view(qtbot):
    widget = CalibrationView()
    qtbot.addWidget(widget)
    return widget


def test_a_card_for_every_device(view):
    view.set_pending_devices(["C23"], ready=["Berry"], icons={"C23": "brain", "Berry": "heart-pulse"})
    assert list(view.cards) == ["C23", "Berry"]
    c23, berry = view.cards["C23"], view.cards["Berry"]
    assert (c23.result, c23.result_label.text(), c23.detail_label.text()) == ("waiting", "Waiting", "Waiting for calibration")
    assert (berry.result, berry.result_label.text(), berry.detail_label.text()) == ("ready", "Ready", "No calibration needed")
    assert view.status_label.text() == "Calibration is required for: C23" and not view.start_button.isEnabled()


def test_calibrating_shows_a_spinner_and_the_time(view):
    view.set_pending_devices(["C23", "Muse"])
    view.set_in_progress(True)
    view.device_step("C23", "started")
    c23 = view.cards["C23"]
    assert c23.result == "calibrating" and c23.spinner.isVisibleTo(c23) and not c23.mark.isVisibleTo(c23)
    c23._started_at -= 42
    view._tick()
    assert c23.detail_label.text() == "Calibrating · 0:42"
    assert view.status_label.text().startswith("Calibration in progress, please wait…")
    view.device_step("C23", "done")
    assert c23.result == "passed" and c23.detail_label.text() == "took 0:42"
    view._tick()
    assert c23.detail_label.text() == "took 0:42"  # the time it took; no longer counting
    view.device_step("Unknown", "started")  # not on this screen: ignored
    assert not view.back_button.isEnabled() and not view.retry_button.isEnabled()
    view.set_in_progress(False)
    assert view.back_button.isEnabled()


def test_results_and_the_reason_of_a_failure(view):
    view.set_pending_devices(["C23", "Sdk"], ready=["Berry"])
    view.set_results({"C23": True, "Sdk": False}, {"Sdk": "Headset not found"})
    assert view.cards["C23"].result_label.text() == "Passed" and view.cards["C23"].result_label.property("state") == "ok"
    sdk = view.cards["Sdk"]
    assert (sdk.result, sdk.result_label.property("state"), sdk.detail_label.text()) == ("failed", "error", "Headset not found")
    assert view.cards["Berry"].result == "ready"  # not calibrated: stays ready
    assert not view.start_button.isEnabled() and view.status_label.text().startswith("Calibration finished with errors")
    view.set_results({"C23": True, "Sdk": True})
    assert view.start_button.isEnabled() and view.cards["Sdk"].detail_label.text() == ""


def test_a_report_with_a_quality_bar_pills_and_its_picture(view, qtbot):
    view.set_pending_devices(["C23"])
    view.set_channel_reports({"C23": REPORT})
    assert not view.channel_group.isHidden() and view.channel_tabs.tabText(0) == "C23"
    tab = view.channel_tabs.widget(0)
    assert tab.quality_bar.segments() == [("good", 2), ("moderate", 1), ("bad", 1)]
    assert "2 good" in tab.legend.text() and "1 bad" in tab.legend.text()
    table = tab.table
    assert table.item(3, 5).text() == "bad"  # kept in the item
    holder = table.cellWidget(3, 5)
    pills = [w for w in holder.findChildren(type(view.channel_group)) if w.property("role") == "quality"]
    assert len(pills) == 1 and pills[0].property("state") == "bad" and pills[0].text_label.text() == "bad"
    assert not view.picture_card.isHidden() and view.picture_title.text() == "CHANNEL MAP · C23"

    view.set_channel_reports({})
    assert view.channel_group.isHidden() and view.picture_card.isHidden()


def test_quality_helpers():
    counts = quality_counts(REPORT)
    assert counts == {"good": 2, "moderate": 1, "bad": 1}
    assert quality_counts({"columns": ["Channel"], "rows": [["A"]]}) == {}
    odd = quality_counts({"columns": ["Quality"], "rows": [["good"], ["unknown"]]})
    assert QualityBar(odd).segments() == [("good", 1), ("other", 1)]
    assert "1 unknown" in quality_legend(odd)


def test_overexposed_is_white_as_in_cortiview(view):
    from collections import Counter

    from src.ui_common import theme
    from src.gui.views.calibration_view import QUALITY_COLORS, quality_pill
    assert QUALITY_COLORS["overexposed"].name() == "#ffffff" == theme.TOKENS.overexposed
    assert quality_pill("overexposed").property("state") == "overexposed"
    assert 'QFrame[role="quality"][state="overexposed"] QLabel { color: #ffffff; }' in theme.build_stylesheet()
    assert '<span style="color:#ffffff">●</span>&nbsp;3 overexposed' in quality_legend(Counter(overexposed=3))

