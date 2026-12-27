"""The largest categories."""
from decimal import Decimal


def top_categories(entries, n):
    if n <= 0:
        return []
    totals = {}
    for e in entries:
        totals[e.category] = totals.get(e.category, Decimal("0")) + e.amount
    return sorted(totals.items(), key=lambda kv: -kv[1])[:n]
