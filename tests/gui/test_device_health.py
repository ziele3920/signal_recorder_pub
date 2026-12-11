"""What a device's chip says while recording, and the measured stream rates."""

from src.gui.services.device_health import OK, RECONNECTING, SLOW, RateMeter, device_health


def berry(count_ppg=0, count_vitals=0):
    return {"name": "Berry", "streams": [
        {"name": "PPG", "kind": "data", "sampling_rate": 200.0, "sample_count": count_ppg},
        {"name": "VITALS", "kind": "data", "sampling_rate": 200.0, "sample_count": count_vitals},
    ]}


def test_rates_come_from_the_sample_counts():
    meter = RateMeter()
    assert meter.update([berry(0, 0)], now=10.0) == {}  # one reading: nothing to compare yet
    rates = meter.update([berry(400, 200)], now=12.0)
    assert rates == {("Berry", "PPG"): 200.0, ("Berry", "VITALS"): 100.0}
    meter.update([berry(400, 200)], now=13.0)
    assert meter.rates[("Berry", "PPG")] == 0.0  # nothing new
    meter.update([berry(10, 10)], now=14.0)  # a counter started again (new worker): no negative rate
    assert meter.rates[("Berry", "PPG")] == 0.0
    meter.reset()
    assert meter.rates == {}


def test_data_flowing_is_ok_with_each_streams_rate():
    health = device_health(berry(), {("Berry", "PPG"): 199.4}, {}, {})
    assert (health.state, health.text) == (OK, "")
    assert health.rates == ["PPG: 199 Hz of 200 Hz", "VITALS: measuring…"]


def test_a_slow_stream_names_the_stream_when_there_are_several():
    health = device_health(berry(), {}, {("Berry", "VITALS"): 45, ("Berry", "PPG"): 80}, {})
    assert (health.state, health.text) == (SLOW, "VITALS slow 45 %")  # the slowest
    single = {"name": "C23", "streams": [{"name": "DATA", "kind": "data", "sampling_rate": 10.0}]}
    assert device_health(single, {}, {("C23", "DATA"): 30}, {}).text == "slow 30 %"


def test_reconnecting_beats_slow_and_says_the_attempt():
    slow = {("Berry", "PPG"): 45}
    assert device_health(berry(), {}, slow, {"Berry": None}).text == "reconnecting"
    health = device_health(berry(), {}, slow, {"Berry": 2})
    assert (health.state, health.text) == (RECONNECTING, "reconnecting · attempt 2")


def test_marker_streams_have_no_rate():
    c23 = {"name": "C23", "streams": [
        {"name": "DATA", "kind": "data", "sampling_rate": 10.0},
        {"name": "MARKERS", "kind": "markers", "sampling_rate": 0.0},
    ]}
    assert device_health(c23, {("C23", "DATA"): 10.0}, {}, {}).rates == ["DATA: 10 Hz of 10 Hz"]
