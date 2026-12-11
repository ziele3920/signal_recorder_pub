"""Times and lengths as people read them."""
from datetime import datetime, timedelta, timezone

import pytest

from src.ui_common.formatting import format_length, format_when


@pytest.mark.parametrize("seconds, text", [(7, "7 s"), (95, "1 min 35 s"), (760, "12 min 40 s"), (7300, "2 h 1 min")])
def test_lengths(seconds, text):
    assert format_length(seconds) == text


def test_when():
    assert format_when(datetime(2026, 10, 1, 9, 5)) == "1 Oct 2026, 09:05"
    utc = datetime(2026, 10, 28, 11, 27, tzinfo=timezone.utc)
    local = utc.astimezone()
    assert format_when(utc) == f"{local.day} {local:%b %Y, %H:%M}"  # shown in local time
    assert format_when(datetime(2026, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=1)))).endswith(
        datetime(2026, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=1))).astimezone().strftime("%H:%M"))
