from __future__ import annotations

from datetime import datetime


def humanize_relative(dt: datetime | None, *, now: datetime | None = None) -> str:
    if dt is None:
        return ""
    now = now or datetime.now()
    delta = now - dt
    secs = int(delta.total_seconds())
    if secs < 0:
        secs = 0
    if secs < 45:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86_400:
        return f"{secs // 3600}h"
    if secs < 7 * 86_400:
        return f"{secs // 86_400}d"
    if dt.year == now.year:
        return dt.strftime("%b %-d")
    return dt.strftime("%b %-d '%y")
