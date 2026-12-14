from datetime import datetime, UTC
import pytest

from portal.schedule_clock import next_run, validate_schedule


@pytest.mark.parametrize("cron,zone,start,expected", [
    ("*/5 * * * *", "UTC", "2026-12-14T15:05:01", "2026-12-14T15:10"),
    ("0 23 * * *", "Europe/Moscow", "2026-12-14T19:59", "2026-12-14T20:00"),
    ("10,40 9-17/2 * * 1-5", "UTC", "2026-12-11T17:40", "2026-12-14T09:10"),
    ("0 0 * * 7", "UTC", "2026-12-12T00:00", "2026-12-13T00:00"),
    ("0 0 1 * 1", "UTC", "2026-12-12T00:00", "2026-12-14T00:00"),
    ("0 0 29 2 *", "UTC", "2096-02-29T00:00", "2104-02-29T00:00"),
    ("30 2 * * *", "Europe/Berlin", "2026-03-28T03:00", "2026-03-30T00:30"),
    ("30 2 * * *", "Europe/Berlin", "2026-10-25T00:30", "2026-10-26T01:30"),
])
def test_next(cron, zone, start, expected):
    utc = lambda t: datetime.fromisoformat(t).replace(tzinfo=UTC)
    assert next_run(cron, zone, utc(start)) == utc(expected)


@pytest.mark.parametrize("cron", ["", "* * * *", "*/0 * * * *", "60 * * * *", "* * 30 2 *",
                                   "1 * * * 8", "* 2-1 * * *", "2/3 * * * *", "0 0 0 * *"])
def test_rejects(cron):
    with pytest.raises(ValueError):
        validate_schedule(cron, "UTC")


def test_no_host_local_time():
    with pytest.raises(ValueError):
        validate_schedule("* * * * *", "../etc/localtime")
    with pytest.raises(ValueError):
        next_run("* * * * *", "UTC", datetime.now())
