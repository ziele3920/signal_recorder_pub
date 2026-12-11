"""One Muse headset can be claimed by one device row only, across worker processes."""

import os
import subprocess
import sys

import pytest

from src.plugins.devices.muse_s_athena.muse_s_athena import MuseSAthena
from tests.helpers import REPO_ROOT, wait_until

HOLD_LOCK = (
    "import sys, time; sys.path.insert(0, sys.argv[1]);"
    "from src.plugins.devices.muse_s_athena.muse_s_athena import MuseSAthena;"
    "m = MuseSAthena(device_name='child'); m._resolved_address = sys.argv[2];"
    "print('locked' if m._acquire_address_lock() else 'busy', flush=True); time.sleep(60)"
)


@pytest.fixture
def address():
    # Unique per test run so a stale lock file elsewhere can't interfere.
    return "AA:BB:CC:DD:%02X:%02X" % (os.getpid() % 256, (os.getpid() // 256) % 256)


def muse(name, address):
    device = MuseSAthena(device_name=name)
    device._resolved_address = address
    return device


def test_second_claim_in_the_same_process_fails(address):
    first, second = muse("m1", address), muse("m2", address)
    try:
        assert first._acquire_address_lock()
        assert not second._acquire_address_lock()
        first._release_address_lock()
        assert second._acquire_address_lock()
    finally:
        first._release_address_lock()
        second._release_address_lock()


def test_claim_of_another_process_blocks_and_is_released_when_it_dies(address):
    child = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(REPO_ROOT), address], stdout=subprocess.PIPE, text=True
    )
    device = muse("parent", address)
    try:
        assert child.stdout.readline().strip() == "locked"
        assert not device._acquire_address_lock()
        child.kill()  # like a crashed worker
        child.wait()
        # Windows frees a dead process's file locks shortly after it ends, not at once.
        assert wait_until(device._acquire_address_lock, timeout=5.0)
    finally:
        device._release_address_lock()
        if child.poll() is None:
            child.kill()
