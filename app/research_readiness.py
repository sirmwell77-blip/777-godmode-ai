"""Archive quality and research-readiness diagnostics.

Readiness means data is suitable for further research checks only. It is not
proof of independent sessions, predictive edge, or a forecast probability.
"""
from datetime import datetime, timezone


MIN_NON_OVERLAPPING_CAPTURES = 3
MIN_NON_OVERLAPPING_TICKS = 1500
STALE_AFTER_SECONDS = 90


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except (TypeError, ValueError):
        return None


def assess_market_readiness(collections, ticks_by_collection, collector_state=None, now=None):
    """Assess one market's archive coverage and quality using non-overlapping captures."""
    now = now or datetime.now(timezone.utc)
    ordered = sorted(collections, key=lambda row: (int(row["start_epoch"]), int(row["end_epoch"]), int(row["id"])))
    accepted = []
    overlaps = []
    last_end = None
    for row in ordered:
        start, end = int(row["start_epoch"]), int(row["end_epoch"])
        if last_end is not None and start <= last_end:
            overlaps.append(int(row["id"]))
            continue
        accepted.append(row)
        last_end = end

    pip_sizes = sorted({int(row["pip_size"]) for row in ordered})
    duplicate_rows = sum(int(row.get("duplicate_rows") or 0) for row in ordered)
    tick_count = 0
    gap_count = 0
    max_gap = 0
    for row in accepted:
        ticks = ticks_by_collection.get(int(row["id"]), [])
        tick_count += len(ticks)
        previous = None
        for tick in ticks:
            epoch = int(tick["epoch"])
            if previous is not None and epoch - previous > 1:
                gap_count += 1
                max_gap = max(max_gap, epoch - previous)
            previous = epoch

    collector = dict(collector_state or {})
    last_tick = _parse_time(collector.get("last_tick_at"))
    age = max(0, int((now - last_tick).total_seconds())) if last_tick else None
    collector_active = collector.get("status") in {"CONNECTING", "RUNNING", "RECONNECTING", "RESTART_PENDING"}
    collector_stale = bool(collector_active and (age is None or age > STALE_AFTER_SECONDS))

    warnings = []
    if not ordered:
        warnings.append("No archived tick captures yet.")
    if len(pip_sizes) > 1:
        warnings.append("Quote precision changed across captures; validate each precision separately.")
    if duplicate_rows:
        warnings.append(f"{duplicate_rows} adjacent duplicate rows were recorded.")
    if gap_count:
        warnings.append(f"{gap_count} timestamp gaps found in accepted captures; largest gap {max_gap}s.")
    if overlaps:
        warnings.append(f"{len(overlaps)} overlapping captures excluded from coverage totals.")
    if collector_stale:
        warnings.append("Collector is marked active but its last tick is stale or unavailable.")
    if len(accepted) < MIN_NON_OVERLAPPING_CAPTURES:
        warnings.append(f"Need at least {MIN_NON_OVERLAPPING_CAPTURES} non-overlapping captures.")
    if tick_count < MIN_NON_OVERLAPPING_TICKS:
        warnings.append(f"Need at least {MIN_NON_OVERLAPPING_TICKS} non-overlapping ticks.")

    if not accepted or len(accepted) < MIN_NON_OVERLAPPING_CAPTURES or tick_count < MIN_NON_OVERLAPPING_TICKS:
        readiness = "INSUFFICIENT_HISTORY"
    elif len(pip_sizes) > 1 or duplicate_rows or gap_count or collector_stale:
        readiness = "CHECK_DATA_QUALITY"
    else:
        readiness = "READY_FOR_FURTHER_RESEARCH"

    return {
        "readiness": readiness,
        "symbol": ordered[0]["symbol"] if ordered else None,
        "capture_count": len(ordered),
        "non_overlapping_capture_count": len(accepted),
        "overlapping_capture_count": len(overlaps),
        "excluded_capture_ids": overlaps,
        "non_overlapping_tick_count": tick_count,
        "quote_precisions": pip_sizes,
        "duplicate_rows": duplicate_rows,
        "timestamp_gap_count": gap_count,
        "largest_timestamp_gap_seconds": max_gap,
        "collector": {
            "status": collector.get("status", "NOT_STARTED"),
            "active": collector_active,
            "last_tick_at": collector.get("last_tick_at"),
            "last_tick_age_seconds": age,
            "stale": collector_stale,
            "reconnects": int(collector.get("reconnects") or 0),
            "last_error": collector.get("last_error"),
        },
        "warnings": warnings,
        "limitations": [
            "Readiness is a data-quality gate, not a trading signal or evidence of predictive edge.",
            "Non-overlapping captures are not verified independent market sessions.",
            "A clean archive does not establish payout-adjusted profitability or future win probability.",
        ],
        "live_trading_enabled": False,
    }
