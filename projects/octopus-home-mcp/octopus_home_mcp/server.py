"""MCP server exposing read-only Octopus Energy tools for one home account."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from mcp.server.mcpserver import MCPServer

from . import tariffs as t
from .client import OctopusClient, OctopusError

mcp = MCPServer(
    "octopus-home",
    instructions=(
        "Read-only tools for one household's Octopus Energy electricity and gas. "
        "All money is in pounds (fields ending _gbp) or pence per kWh (fields ending _p_per_kwh), "
        "and all prices include VAT. Dates are YYYY-MM-DD in UK local time. "
        "Costs are estimates built from half-hourly smart meter readings and published tariff rates; "
        "they may differ from the bill. Say so when giving figures to the person."
    ),
)

MAX_DAYS = 400
_client: OctopusClient | None = None


def get_client() -> OctopusClient:
    global _client
    if _client is None:
        _client = OctopusClient()
    return _client


def set_client(client: OctopusClient | None) -> None:
    """Used by tests to inject a client."""
    global _client
    _client = client


def _fuel(fuel: str) -> str:
    fuel = fuel.lower().strip()
    if fuel not in ("electricity", "gas"):
        raise ValueError("fuel must be 'electricity' or 'gas'")
    return fuel


def _period(start_date: str, end_date: str):
    first, last = t.parse_date(start_date), t.parse_date(end_date)
    start, end = t.period_bounds(first, last)
    if (last - first).days + 1 > MAX_DAYS:
        raise ValueError(f"Choose a range of at most {MAX_DAYS} days")
    return first, last, start, end


def _readings(client: OctopusClient, fuel: str, meter: dict, start, end) -> list[dict]:
    rows = client.consumption(fuel, meter, start, end)
    if fuel == "gas" and os.environ.get("OCTOPUS_GAS_UNITS", "kwh").lower() == "m3":
        # Older (SMETS1) gas meters report cubic metres: volume correction x calorific value / 3.6.
        factor = 1.02264 * 39.5 / 3.6
        rows = [{**r, "consumption": float(r["consumption"]) * factor} for r in rows]
    return rows


def _agreement_segments(agreements: list[dict], start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    segments = []
    for a in agreements:
        a_from = t.parse_dt(a["valid_from"])
        a_to = t.parse_dt(a["valid_to"]) if a.get("valid_to") else end
        s, e = max(a_from, start), min(a_to, end)
        if s < e:
            segments.append((a["tariff_code"], s, e))
    return sorted(segments, key=lambda seg: seg[1])


def _price_segment(client, fuel, tariff_code, readings, seg_start, seg_end) -> dict:
    first = seg_start.astimezone(t.LONDON).date()
    last = (seg_end - timedelta(seconds=1)).astimezone(t.LONDON).date()
    unit = t.RateTable(client.rates(fuel, tariff_code, "standard-unit-rates", seg_start, seg_end))
    standing = t.RateTable(client.rates(fuel, tariff_code, "standing-charges", seg_start, seg_end))
    inside = [r for r in readings if seg_start <= t.parse_dt(r["interval_start"]) < seg_end]
    return t.price(inside, unit, standing, first, last)


def _coverage_note(result: dict) -> list[str]:
    notes = []
    if result["readings_without_a_rate"]:
        notes.append(f"{result['readings_without_a_rate']} half-hour readings had no published rate and cost nothing in this estimate.")
    if result["days_without_a_standing_charge"]:
        notes.append(f"{result['days_without_a_standing_charge']} days had no published standing charge.")
    return notes


@mcp.tool()
def account_summary() -> dict:
    """Show which meters and tariffs are on the account (meter numbers are masked)."""
    meters = get_client().meters()
    out = {}
    for fuel, m in meters.items():
        out[fuel] = {
            "meter_point_ending": str(m["id"])[-4:],
            "agreements": [
                {"tariff_code": a["tariff_code"], "from": a["valid_from"], "to": a.get("valid_to")}
                for a in m["agreements"]
            ],
        }
    return out


@mcp.tool()
def usage(fuel: str, start_date: str, end_date: str, group_by: str = "day") -> dict:
    """Energy used in kWh between two dates (inclusive), grouped by 'day' or 'month'."""
    fuel = _fuel(fuel)
    _, _, start, end = _period(start_date, end_date)
    client = get_client()
    meter = client.meters().get(fuel)
    if not meter:
        raise OctopusError(f"No {fuel} meter on the account")
    rows = _readings(client, fuel, meter, start, end)
    grouped = t.group_usage(rows, group_by)
    return {"fuel": fuel, "unit": "kWh", "total_kwh": round(sum(g["kwh"] for g in grouped), 3), "periods": grouped}


@mcp.tool()
def cost(fuel: str, start_date: str, end_date: str) -> dict:
    """Estimated cost of what was actually used, on the tariffs actually in force, including standing charge."""
    fuel = _fuel(fuel)
    first, last, start, end = _period(start_date, end_date)
    client = get_client()
    meter = client.meters().get(fuel)
    if not meter:
        raise OctopusError(f"No {fuel} meter on the account")
    segments = _agreement_segments(meter["agreements"], start, end)
    if not segments:
        raise OctopusError("No tariff agreement covers that period")
    readings = _readings(client, fuel, meter, start, end)
    parts, used = [], []
    for code, s, e in segments:
        parts.append(_price_segment(client, fuel, code, readings, s, e))
        used.append(code)
    result = t.merge_prices(parts)
    result.update({"fuel": fuel, "tariffs_used": used, "notes": _coverage_note(result)})
    return result


@mcp.tool()
def compare_tariff(fuel: str, tariff_code: str, start_date: str, end_date: str) -> dict:
    """What the same usage would have cost on another published tariff (use list_tariffs for codes)."""
    fuel = _fuel(fuel)
    first, last, start, end = _period(start_date, end_date)
    client = get_client()
    meter = client.meters().get(fuel)
    if not meter:
        raise OctopusError(f"No {fuel} meter on the account")
    readings = _readings(client, fuel, meter, start, end)
    segments = _agreement_segments(meter["agreements"], start, end)
    if not segments:
        raise OctopusError("No tariff agreement covers that period")
    actual = t.merge_prices([_price_segment(client, fuel, c, readings, s, e) for c, s, e in segments])
    alternative = _price_segment(client, fuel, tariff_code, readings, start, end)
    notes = _coverage_note(alternative) + [
        "Uses your real half-hourly usage priced at the other tariff's published rates, so it does not "
        "assume you would change when you use energy.",
        "Tariffs tied to a smart device or charger (such as Intelligent Octopus Go) only give their cheap "
        "rate if the device schedules the charging; treat this as an estimate.",
    ]
    return {
        "fuel": fuel,
        "actual": {**actual, "tariffs": [c for c, _, _ in segments]},
        "alternative": {**alternative, "tariff": tariff_code},
        "difference_gbp": round(alternative["total_gbp"] - actual["total_gbp"], 2),
        "meaning": "negative difference means the alternative would have been cheaper",
        "notes": notes,
    }


@mcp.tool()
def list_tariffs(fuel: str) -> dict:
    """Current Octopus household tariffs with the tariff code for your region, ready for compare_tariff."""
    fuel = _fuel(fuel)
    client = get_client()
    meter = client.meters().get(fuel)
    if not meter or not meter["agreements"]:
        raise OctopusError(f"No {fuel} agreement found")
    region = t.region_letter(meter["agreements"][-1]["tariff_code"])
    key = "single_register_electricity_tariffs" if fuel == "electricity" else "single_register_gas_tariffs"
    out = []
    for p in client.current_products():
        if p.get("available_to") or p.get("is_prepay") or p.get("brand") not in (None, "OCTOPUS_ENERGY"):
            continue
        detail = client.product(p["code"]).get(key, {}).get(f"_{region}")
        if not detail:
            continue
        dd = detail.get("direct_debit_monthly") or next(iter(detail.values()), None)
        if dd and "code" in dd:
            out.append({"name": p.get("display_name"), "tariff_code": dd["code"], "variable": p.get("is_variable")})
    return {"fuel": fuel, "region_letter": region, "tariffs": out}


@mcp.tool()
def cheapest_charging_window(hours: float = 4, within_hours: int = 24) -> dict:
    """Cheapest block of electricity time in the next few hours on your current tariff (for EV charging)."""
    if not 0.5 <= hours <= 24 or not 1 <= within_hours <= 48:
        raise ValueError("hours must be 0.5-24 and within_hours 1-48")
    client = get_client()
    meter = client.meters().get("electricity")
    if not meter or not meter["agreements"]:
        raise OctopusError("No electricity agreement found")
    current = [a for a in meter["agreements"] if not a.get("valid_to")] or meter["agreements"][-1:]
    code = current[-1]["tariff_code"]
    now = datetime.now(t.UTC)
    start = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0) + timedelta(minutes=30)
    until = start + timedelta(hours=within_hours)
    table = t.RateTable(client.rates("electricity", code, "standard-unit-rates", start, until))
    best = t.cheapest_window(table, start, until, hours)
    if best is None:
        return {"tariff_code": code, "result": "No complete window with published rates yet. Tomorrow's rates may not be out."}
    flat = table.at(start) is not None and all(
        table.at(start + timedelta(minutes=30 * i)) in (None, table.at(start)) for i in range(within_hours * 2)
    )
    return {
        "tariff_code": code,
        **best,
        "note": "Your tariff has one flat rate, so every time costs the same." if flat else "Based on published rates.",
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
