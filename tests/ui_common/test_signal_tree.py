"""The signals to plot as a tree device › stream › signal: counts, All / None, the filter, one
selection change per click, and the streams a right click stands for."""
import pytest
from PyQt6.QtCore import QPoint, Qt

from src.ui_common.widgets.signal_tree import SignalTree

KEYS = ["C23:DATA:S1-D1 760", "C23:DATA:S1-D1 850", "Berry:PPG:pleth", "Berry:PPG:ir_adc", "Berry:VITALS:spo2"]


@pytest.fixture
def signals(qtbot):
    widget = SignalTree()
    qtbot.addWidget(widget)
    widget.resize(300, 600)
    widget.show()
    widget.selected = []
    widget.selection_changed.connect(lambda keys: widget.selected.append(sorted(keys)))
    return widget


def tree(widget):
    """[(device, count, [(stream, count, [signals])])]."""
    result = []
    for i in range(widget.tree.topLevelItemCount()):
        device = widget.tree.topLevelItem(i)
        streams = []
        for j in range(device.childCount()):
            stream = device.child(j)
            streams.append((stream.text(0), stream.text(1), [stream.child(k).text(0) for k in range(stream.childCount())]))
        result.append((device.text(0), device.text(1), streams))
    return result


def test_signals_are_grouped_by_device_and_stream(signals):
    signals.set_signal_keys(KEYS)
    assert signals.signal_count() == 5 and signals.checked_keys() == KEYS
    assert tree(signals) == [
        ("C23", "2 of 2", [("DATA", "2 of 2", ["S1-D1 760", "S1-D1 850"])]),
        ("Berry", "3 of 3", [("PPG", "2 of 2", ["pleth", "ir_adc"]), ("VITALS", "1 of 1", ["spo2"])]),
    ]
    assert signals.selected == []  # listing them is not a change


def test_only_the_given_signals_start_ticked(signals):
    signals.set_signal_keys(KEYS, checked=["Berry:PPG:pleth"])
    assert signals.checked_keys() == ["Berry:PPG:pleth"]
    berry = signals.tree.topLevelItem(1)
    assert berry.text(1) == "1 of 3" and berry.checkState(0) == Qt.CheckState.PartiallyChecked
    assert signals.tree.topLevelItem(0).checkState(0) == Qt.CheckState.Unchecked


def test_a_stream_with_many_signals_starts_collapsed(signals):
    many = [f"C23:DATA:ch{i}" for i in range(20)] + ["Berry:PPG:pleth"]
    signals.set_signal_keys(many)
    assert not signals.tree.topLevelItem(0).child(0).isExpanded()
    assert signals.tree.topLevelItem(1).child(0).isExpanded()


def test_unticking_a_stream_hides_its_signals_and_updates_the_counts(signals, qtbot):
    signals.set_signal_keys(KEYS)
    berry = signals.tree.topLevelItem(1)
    berry.child(0).setCheckState(0, Qt.CheckState.Unchecked)  # PPG
    qtbot.waitUntil(lambda: bool(signals.selected) and len(signals.selected[-1]) == 3)
    assert signals.selected == [["Berry:VITALS:spo2", "C23:DATA:S1-D1 760", "C23:DATA:S1-D1 850"]]  # once
    assert berry.checkState(0) == Qt.CheckState.PartiallyChecked and berry.text(1) == "1 of 3"
    signals.clear_all_button.click()
    assert signals.selected[-1] == [] and signals.tree.topLevelItem(0).text(1) == "0 of 2"
    signals.select_all_button.click()
    assert len(signals.selected[-1]) == 5


def test_the_filter_keeps_matching_signals_and_their_groups(signals):
    signals.set_signal_keys(KEYS)
    signals.filter_edit.setText("850")
    c23, berry = signals.tree.topLevelItem(0), signals.tree.topLevelItem(1)
    assert not c23.isHidden() and berry.isHidden()
    assert [c23.child(0).child(i).isHidden() for i in range(2)] == [True, False]
    signals.filter_edit.setText("vitals")  # a stream's name shows all its signals
    assert berry.child(1).child(0).isHidden() is False and berry.child(0).isHidden()
    signals.clear_all_button.click()  # only what is shown
    assert signals.selected[-1] == ["Berry:PPG:ir_adc", "Berry:PPG:pleth", "C23:DATA:S1-D1 760", "C23:DATA:S1-D1 850"]


def test_a_right_click_stands_for_its_streams(signals, qtbot):
    signals.set_signal_keys(KEYS)
    berry = signals.tree.topLevelItem(1)
    assert SignalTree.stream_ids_at(berry) == ["Berry:PPG", "Berry:VITALS"]  # a device: all its streams
    assert SignalTree.stream_ids_at(berry.child(0)) == ["Berry:PPG"]  # a stream
    assert SignalTree.stream_ids_at(berry.child(0).child(1)) == ["Berry:PPG"]  # a signal: its stream

    requests = []
    signals.menu_requested.connect(lambda stream_ids, key, at: requests.append((stream_ids, key, at)))
    row = signals.tree.visualItemRect(berry.child(1)).center()
    signals.tree.customContextMenuRequested.emit(row)
    assert requests[0][:2] == (["Berry:VITALS"], "") and isinstance(requests[0][2], QPoint)  # a stream
    signals.tree.customContextMenuRequested.emit(signals.tree.visualItemRect(berry.child(0).child(1)).center())
    assert requests[1][:2] == (["Berry:PPG"], "Berry:PPG:ir_adc")  # a signal
    signals.tree.customContextMenuRequested.emit(QPoint(5, 590))  # below the rows: nothing
    assert len(requests) == 2
