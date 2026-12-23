"""How money and check times are written, everywhere."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal


def fmt_inr(val: Decimal | float | int | None) -> str:
    """₹1,23,456: whole rupees, Indian grouping."""
    n = int(Decimal(str(val or 0)).quantize(Decimal(1), rounding=ROUND_DOWN))
    sign, s = ("-" if n < 0 else ""), str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while head:
            parts.insert(0, head[-2:])
            head = head[:-2]
        s = ",".join([*parts, tail])
    return f"{sign}₹{s}"


def format_freshness_label(scraped_at: datetime | None, now: datetime | None = None) -> str:
    if scraped_at is None:
        return "check time unknown"
    ts = scraped_at if scraped_at.tzinfo else scraped_at.replace(tzinfo=timezone.utc)
    mins = max(0, int(((now or datetime.now(timezone.utc)) - ts).total_seconds())) // 60
    if mins < 1:
        return "checked just now"
    if mins < 60:
        return f"checked {mins} min ago"
    return f"checked {mins // 60} hr ago" if mins < 1440 else f"checked {mins // 1440}d ago"
