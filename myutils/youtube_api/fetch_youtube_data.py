# fetch_youtube_data.py
# ---------------------------------------------
# YouTube Data API

from datetime import date, datetime, time, timedelta, timezone

from .converters import (
    channel_from_api_item,
    parse_duration,
    video_from_api_item,
    video_from_search_item,
    video_from_playlist_item,
)


def to_utc_z(value, end_date=False):
    """Convert a date/time value to a UTC RFC 3339 string ending in Z.

    Date-only values represent midnight. When end_date is True, the exclusive
    upper boundary is midnight at the start of the following day. Naive
    datetimes are treated as UTC; timezone-aware datetimes are converted to UTC.
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        target_date = value + timedelta(days=1) if end_date else value
        dt = datetime.combine(target_date, time.min)
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            raise ValueError("date is required")

        try:
            # strptime accepts both zero-padded and short month/day values.
            parsed_date = datetime.strptime(normalized, "%Y-%m-%d").date()
        except ValueError:
            try:
                dt = datetime.fromisoformat(
                    normalized[:-1] + "+00:00"
                    if normalized.endswith(("Z", "z"))
                    else normalized
                )
            except ValueError as exc:
                raise ValueError(f"invalid date: {value}") from exc
        else:
            target_date = (
                parsed_date + timedelta(days=1) if end_date else parsed_date
            )
            dt = datetime.combine(target_date, time.min)
    else:
        raise TypeError("value must be a date, datetime, string, or None")

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

