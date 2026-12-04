"""Pure functions: rate lookup, pricing, grouping. No network, no environment."""
from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
UTC = timezone.utc


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"'{value}' is not a date in YYYY-MM-DD form") from None


def local_midnight_utc(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=LONDON).astimezone(UTC)


def period_bounds(first_day: date, last_day: date) -> tuple[datetime, datetime]:
    """UTC bounds covering local days first_day..last_day inclusive."""
    if last_day < first_day:
        raise ValueError("end_date is before start_date")
    return local_midnight_utc(first_day), local_midnight_utc(last_day + timedelta(days=1))


def product_code(tariff_code: str) -> str:
    """E-1R-VAR-22-11-01-C -> VAR-22-11-01. Only single-register tariffs are supported."""
    parts = tariff_code.split("-")
    if len(parts) < 4 or parts[0] not in ("E", "G"):
        raise ValueError(f"'{tariff_code}' is not an Octopus tariff code")
    if parts[1] != "1R":
        raise ValueError(
            f"'{tariff_code}' is a multi-register tariff (such as Economy 7); only single-rate tariffs are supported"
        )
    return "-".join(parts[2:-1])


def region_letter(tariff_code: str) -> str:
    return tariff_code.split("-")[-1]


class RateTable:
    """Rates in pence inc VAT, each valid from/to a moment (valid_to may be open)."""

    def __init__(self, rows: list[dict]):
        rows = sorted(rows, key=lambda r: parse_dt(r["valid_from"]))
        self._starts = [parse_dt(r["valid_from"]) for r in rows]
        self._ends = [parse_dt(r["valid_to"]) if r.get("valid_to") else None for r in rows]
        self._values = [float(r["value_inc_vat"]) for r in rows]

    def at(self, moment: datetime) -> float | None:
        i = bisect_right(self._starts, moment) - 1
        if i < 0:
            return None
        end = self._ends[i]
        if end is not None and moment >= end:
            return None
        return self._values[i]


def price(readings: list[dict], unit: RateTable, standing: RateTable, first_day: date, last_day: date) -> dict:
    kwh = energy_p = 0.0
    unpriced = 0
    for r in readings:
        c = float(r["consumption"])
        kwh += c
        rate = unit.at(parse_dt(r["interval_start"]))
        if rate is None:
            unpriced += 1
        else:
            energy_p += c * rate
    standing_p = 0.0
    days = missing_days = 0
    d = first_day
    while d <= last_day:
        days += 1
        rate = standing.at(local_midnight_utc(d))
        if rate is None:
            missing_days += 1
        else:
            standing_p += rate
        d += timedelta(days=1)
    return {
        "kwh": round(kwh, 3),
        "days": days,
        "energy_cost_gbp": round(energy_p / 100, 2),
        "standing_charge_gbp": round(standing_p / 100, 2),
        "total_gbp": round((energy_p + standing_p) / 100, 2),
        "average_unit_rate_p_per_kwh": round(energy_p / kwh, 2) if kwh else None,
        "readings_without_a_rate": unpriced,
        "days_without_a_standing_charge": missing_days,
    }


def merge_prices(parts: list[dict]) -> dict:
    kwh = sum(p["kwh"] for p in parts)
    energy = sum(p["energy_cost_gbp"] for p in parts)
    return {
        "kwh": round(kwh, 3),
        "days": sum(p["days"] for p in parts),
        "energy_cost_gbp": round(energy, 2),
        "standing_charge_gbp": round(sum(p["standing_charge_gbp"] for p in parts), 2),
        "total_gbp": round(sum(p["total_gbp"] for p in parts), 2),
        "average_unit_rate_p_per_kwh": round(energy * 100 / kwh, 2) if kwh else None,
        "readings_without_a_rate": sum(p["readings_without_a_rate"] for p in parts),
        "days_without_a_standing_charge": sum(p["days_without_a_standing_charge"] for p in parts),
    }


def group_usage(readings: list[dict], group_by: str) -> list[dict]:
    if group_by not in ("day", "month"):
        raise ValueError("group_by must be 'day' or 'month'")
    totals: dict[str, float] = {}
    for r in readings:
        local = parse_dt(r["interval_start"]).astimezone(LONDON)
        key = local.strftime("%Y-%m-%d" if group_by == "day" else "%Y-%m")
        totals[key] = totals.get(key, 0.0) + float(r["consumption"])
    return [{"period": k, "kwh": round(v, 3)} for k, v in sorted(totals.items())]


def cheapest_window(table: RateTable, start: datetime, until: datetime, hours: float) -> dict | None:
    """Cheapest contiguous run of half-hour slots that all have a published rate."""
    n = max(1, round(hours * 2))
    slots: list[tuple[datetime, float | None]] = []
    t = start
    while t < until:
        slots.append((t, table.at(t)))
        t += timedelta(minutes=30)
    best = None
    for i in range(len(slots) - n + 1):
        window = slots[i : i + n]
        if any(rate is None for _, rate in window):
            continue
        avg = sum(rate for _, rate in window) / n
        if best is None or avg < best[0] - 1e-9:
            best = (avg, window[0][0], window[-1][0] + timedelta(minutes=30))
    if best is None:
        return None
    avg, s, e = best
    return {
        "start": s.astimezone(LONDON).isoformat(timespec="minutes"),
        "end": e.astimezone(LONDON).isoformat(timespec="minutes"),
        "average_unit_rate_p_per_kwh": round(avg, 2),
    }
