import asyncio

import pytest

from tests.fakes.fake_device import FakeDevice


@pytest.mark.parametrize(
    "second_name, error",
    [
        ("Dev", "Device name 'Dev' is already used (device names must be unique, ignoring case)"),
        ("DEV", "Device name 'DEV' is already used (device names must be unique, ignoring case)"),
        ("a/b", "Device name 'a/b' must not contain '/'"),
        ("", "Device name '' must not be empty"),
    ],
)
def test_device_names_are_checked(devices_controller, second_name, error):
    assert devices_controller.add_device(FakeDevice(device_name="Dev"))
    assert devices_controller.device_name_error(second_name) == error
    assert not devices_controller.add_device(FakeDevice(device_name=second_name))
    assert [d.device_name for d in devices_controller.devices] == ["Dev"]


def test_the_same_instance_is_not_added_twice(devices_controller):
    device = FakeDevice(device_name="Dev")
    assert devices_controller.add_device(device)
    assert not devices_controller.add_device(device)


def test_fan_out_reports_each_device(devices_controller):
    ok = FakeDevice(device_name="Ok")
    refuses = FakeDevice(device_name="Refuses", fail=["connect"])
    raises = FakeDevice(device_name="Raises", raise_on=["connect"])
    for device in (ok, refuses, raises):
        devices_controller.add_device(device)

    results = asyncio.run(devices_controller.connect())
    assert results == {"Ok": True, "Refuses": False, "Raises": False}
    assert devices_controller.get_connected_devices() == [ok]


def test_calibrate_only_devices_that_need_it(devices_controller):
    plain = FakeDevice(device_name="Plain")
    needs = FakeDevice(device_name="Needs", needs_calibration=True)
    devices_controller.add_device(plain)
    devices_controller.add_device(needs)

    async def scenario():
        await devices_controller.connect()
        return await devices_controller.calibrate()

    assert asyncio.run(scenario()) == {"Needs": True}
    assert "calibrate" not in plain.calls and needs.is_calibrated()


def test_a_cancelled_device_call_counts_as_failed(devices_controller):
    devices_controller.add_device(FakeDevice(device_name="Slow", delay_s={"connect": 5.0}))
    devices_controller.add_device(FakeDevice(device_name="Fast"))

    async def scenario():
        connecting = asyncio.create_task(devices_controller.connect())
        await asyncio.sleep(0.1)
        for task in asyncio.all_tasks():  # the per-device calls of the fan-out
            if task.get_coro().__qualname__.endswith("_fan_out.<locals>.call") and not task.done():
                task.cancel()  # only the slow device's call is still running
        return await connecting

    assert asyncio.run(scenario()) == {"Slow": False, "Fast": True}


def test_lifecycle_calls_on_one_device_never_overlap(devices_controller):
    """A restore attempt and a stop on the same device run one after the other."""
    device = FakeDevice(device_name="Dev", delay_s={"restore": 0.5})
    devices_controller.add_device(device)

    async def scenario():
        await devices_controller.connect()
        await devices_controller.start_reading()
        device.stall_after = 0  # stalled: the restore will start it again
        restore = asyncio.create_task(devices_controller.attempt_device_restore("Dev"))
        await asyncio.sleep(0.1)  # the restore is waiting inside the device
        stop = await devices_controller.stop_reading()
        return await restore, stop

    restored, stopped = asyncio.run(scenario())
    assert restored and stopped == {"Dev": True}
    # Without the lock the stop would run during the restore and be undone by it.
    assert device.calls == ["connect", "start", "restore", "stop"]
    assert not device.is_reading()


def test_attempt_device_restore_in_process(devices_controller):
    device = FakeDevice(device_name="Dev")
    devices_controller.add_device(device)
    assert asyncio.run(devices_controller.attempt_device_restore("Dev")) == "soft"
    # In-process devices have no worker to restart: always the soft restore.
    assert asyncio.run(devices_controller.attempt_device_restore("Dev", force_recycle=True)) == "soft"
    assert device.calls == ["restore", "restore"]
    assert asyncio.run(devices_controller.attempt_device_restore("Missing")) is None
    device.fail.add("restore")
    assert asyncio.run(devices_controller.attempt_device_restore("Dev")) is None


def test_each_device_step_is_reported(devices_controller):
    """A progress display hears when each device starts and ends a step."""
    steps = []
    devices_controller.on_device_step = lambda *step: steps.append(step)
    for device in (FakeDevice(device_name="Ok"), FakeDevice(device_name="Refuses", fail=["connect"]),
                   FakeDevice(device_name="Raises", raise_on=["connect"])):
        devices_controller.add_device(device)

    asyncio.run(devices_controller.connect())
    ends = {"Ok": "done", "Refuses": "failed", "Raises": "failed"}
    assert sorted(steps) == sorted(
        [(name, "connect", "started") for name in ends] + [(name, "connect", end) for name, end in ends.items()])
    for name, end in ends.items():
        assert steps.index((name, "connect", "started")) < steps.index((name, "connect", end))


def test_every_lifecycle_call_is_a_step(devices_controller):
    steps = []
    devices_controller.on_device_step = lambda *step: steps.append(step)
    devices_controller.add_device(FakeDevice(device_name="Dev", needs_calibration=True))

    async def scenario():
        await devices_controller.connect()
        await devices_controller.calibrate()
        await devices_controller.start_reading()
        await devices_controller.stop_reading()
        await devices_controller.disconnect()

    asyncio.run(scenario())
    assert [(step, status) for _, step, status in steps] == [
        (step, status) for step in ("connect", "calibrate", "start", "stop", "disconnect")
        for status in ("started", "done")]


def test_a_cancelled_call_is_a_failed_step(devices_controller):
    steps = []
    devices_controller.on_device_step = lambda *step: steps.append(step)
    devices_controller.add_device(FakeDevice(device_name="Slow", delay_s={"connect": 5.0}))

    async def scenario():
        connecting = asyncio.create_task(devices_controller.connect())
        await asyncio.sleep(0.1)
        connecting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await connecting

    asyncio.run(scenario())
    assert steps == [("Slow", "connect", "started"), ("Slow", "connect", "failed")]


def test_a_broken_step_callback_does_not_break_the_device_call(devices_controller, caplog):
    devices_controller.on_device_step = lambda *step: 1 / 0
    devices_controller.add_device(FakeDevice(device_name="Dev"))
    assert asyncio.run(devices_controller.connect()) == {"Dev": True}
    assert "Device step callback error" in caplog.text
