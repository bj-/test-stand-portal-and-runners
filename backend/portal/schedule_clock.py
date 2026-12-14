"""Shared five-field cron for Portal and the standalone scheduler (stdlib + tzdata)."""
from datetime import UTC, datetime, timedelta
from functools import lru_cache
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_FIELD = re.compile(r"(\*|[0-9]{1,2}(?:-[0-9]{1,2})?)(?:/([0-9]{1,2}))?")


def _values(field: str, minimum: int, maximum: int) -> tuple[int, ...]:
    values = set()
    for part in field.split(","):
        match = _FIELD.fullmatch(part)
        if not match:
            raise ValueError("Ожидаются числа, *, диапазоны, списки и шаг /N")
        span, step_text = match.groups()
        step = int(step_text or "1")
        if span == "*":
            start, end = minimum, maximum
        else:
            left, _, right = span.partition("-")
            if step_text and not right:
                raise ValueError("Для шага укажите * или диапазон")
            start, end = int(left), int(right or left)
        if step < 1 or not minimum <= start <= end <= maximum:
            raise ValueError(f"Допустимый диапазон {minimum}..{maximum}, шаг от 1")
        values.update(range(start, end + 1, step))
    return tuple(sorted(values))


@lru_cache(maxsize=512)
def _parse(cron: str, timezone: str):
    if len(cron) > 160 or len(cron.split()) != 5:
        raise ValueError("Cron должен содержать пять полей")
    if not re.fullmatch(r"[A-Za-z0-9_+/-]{1,80}", timezone):
        raise ValueError("Укажите часовой пояс IANA")
    try:
        zone = ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Неизвестный часовой пояс") from exc
    m, h, dom, month, dow = cron.split()
    weekdays = {v % 7 for v in _values(dow, 0, 7)}
    return (_values(m, 0, 59), _values(h, 0, 23), _values(dom, 1, 31),
            _values(month, 1, 12), weekdays, dom.startswith("*") or dow.startswith("*"), zone)


def next_run(cron: str, timezone: str, after: datetime) -> datetime:
    """Next UTC instant. Skip nonexistent minutes and run repeated wall times once."""
    if after.tzinfo is None:
        raise ValueError("Укажите время с часовым поясом")
    minutes, hours, days, months, weekdays, require_both, zone = _parse(cron, timezone)
    after = after.astimezone(UTC)
    local = after.astimezone(zone)
    # Eight years cover the leap-day gap across a non-leap century.
    for offset in range(8 * 366 + 1):
        day = local.date() + timedelta(days=offset)
        if day.month not in months:
            continue
        dom, dow = day.day in days, day.isoweekday() % 7 in weekdays
        if not ((dom and dow) if require_both else (dom or dow)):
            continue
        for hour in hours:
            if not offset and hour < local.hour:
                continue
            for minute in minutes:
                if not offset and hour == local.hour and minute <= local.minute:
                    continue
                wall = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
                utc = wall.astimezone(UTC)
                if utc > after and utc.astimezone(zone) == wall:
                    return utc
    raise ValueError("В календаре нет подходящей даты")


def validate_schedule(cron: str, timezone: str) -> None:
    next_run(cron, timezone, datetime.now(UTC))
