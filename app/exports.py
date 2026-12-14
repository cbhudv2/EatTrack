"""Plain JSON exports keyed by calendar date, including missing days explicitly."""

import calendar
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.models import SCHEMA_VERSION, TAG_SCHEMA_VERSION, normalized_meal, parse_date, totals


def date_range(start: str, end: str) -> tuple[date, date]:
    first, last = parse_date(start), parse_date(end)
    if first > last:
        raise ValueError("Start date must be on or before end date")
    if (last - first).days > 3660:
        raise ValueError("Export at most ten years at a time")
    return first, last


def monthly_ranges(start: date, end: date) -> list[tuple[str, str]]:
    ranges = []
    current = start
    while current <= end:
        last = min(end, current.replace(day=calendar.monthrange(current.year, current.month)[1]))
        ranges.append((current.isoformat(), last.isoformat()))
        if last == end:
            break
        current = last + timedelta(days=1)
    return ranges


def build_export(
    logs: list[dict[str, Any]],
    start: str,
    end: str,
    timezone: str,
) -> dict[str, Any]:
    first, last = date_range(start, end)
    by_day: dict[str, list[dict[str, Any]]] = {}
    for log in logs:
        if log["status"] != "logged":
            continue
        for meal in log["meals"]:
            if start <= meal["date"] <= end:
                by_day.setdefault(meal["date"], []).append(
                    {
                        **normalized_meal(meal),
                        "log_id": str(log["_id"]),
                        "description": log["current_text"],
                        "original_description": log.get(
                            "original_description", log["current_text"]
                        ),
                        "english_description": log.get("english_description"),
                        "source_schema_version": log.get("schema_version", 1),
                        "translator": log.get("translator"),
                        "received_at": log["received_at"].isoformat(),
                        "timezone": log["timezone"],
                        "estimator": log["estimator"],
                    }
                )
    days = []
    day = first
    while day <= last:
        key = day.isoformat()
        meals = by_day.get(key, [])
        days.append(
            {
                "date": key,
                "has_logs": bool(meals),
                "completeness": "unknown",
                "totals": totals(meals) if meals else None,
                "tags": sorted({tag for meal in meals for tag in meal["tags"]}),
                "meals": meals,
            }
        )
        if day == last:
            break
        day += timedelta(days=1)
    return {
        "schema_version": SCHEMA_VERSION,
        "tag_schema_version": TAG_SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "timezone": timezone,
        "date_from": start,
        "date_to": end,
        "days": days,
    }
