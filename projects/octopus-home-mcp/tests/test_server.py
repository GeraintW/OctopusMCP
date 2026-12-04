import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from octopus_home_mcp import server, tariffs as t
from octopus_home_mcp.client import BASE, OctopusClient, OctopusError

UTC = timezone.utc


def half_hours(day: str, kwh: float):
    start = datetime.fromisoformat(day).replace(tzinfo=UTC)
    return [
        {"interval_start": (start + timedelta(minutes=30 * i)).isoformat().replace("+00:00", "Z"), "consumption": kwh}
        for i in range(48)
    ]


class FakeAPI:
    """Maps URL path fragments to JSON pages."""

    def __init__(self):
        self.calls = []
        self.routes = {}

    def __call__(self, url, auth):
        self.calls.append((url, auth))
        for fragment, payload in self.routes.items():
            if fragment in url:
                return payload
        raise AssertionError(f"unexpected URL {url}")


ACCOUNT = {
    "properties": [
        {
            "moved_out_at": None,
            "electricity_meter_points": [
                {
                    "mpan": "1234567890123",
                    "is_export": False,
                    "meters": [{"serial_number": "E1"}],
                    "agreements": [
                        {"tariff_code": "E-1R-VAR-22-11-01-C", "valid_from": "2024-01-01T00:00:00Z", "valid_to": None}
                    ],
                }
            ],
            "gas_meter_points": [
                {
                    "mprn": "9876543210",
                    "meters": [{"serial_number": "G1"}],
                    "agreements": [
                        {"tariff_code": "G-1R-VAR-22-11-01-C", "valid_from": "2024-01-01T00:00:00Z", "valid_to": None}
                    ],
                }
            ],
        }
    ]
}


def flat_rates(value):
    return {"results": [{"valid_from": "2024-01-01T00:00:00Z", "valid_to": None, "value_inc_vat": value}]}


@pytest.fixture
def api():
    fake = FakeAPI()
    fake.routes = {
        "/v1/accounts/A-1/": ACCOUNT,
        "electricity-meter-points/1234567890123/meters/E1/consumption": {"results": half_hours("2025-03-01", 0.25)},
        "gas-meter-points/9876543210/meters/G1/consumption": {"results": half_hours("2025-03-01", 0.5)},
        "VAR-22-11-01/electricity-tariffs/E-1R-VAR-22-11-01-C/standard-unit-rates": flat_rates(25.0),
        "VAR-22-11-01/electricity-tariffs/E-1R-VAR-22-11-01-C/standing-charges": flat_rates(50.0),
        "VAR-22-11-01/gas-tariffs/G-1R-VAR-22-11-01-C/standard-unit-rates": flat_rates(6.0),
        "VAR-22-11-01/gas-tariffs/G-1R-VAR-22-11-01-C/standing-charges": flat_rates(30.0),
        # Go-style: 7p from 00:30 to 05:30 UTC, 30p otherwise (GMT in March)
        "GO-1/electricity-tariffs/E-1R-GO-1-C/standard-unit-rates": {
            "results": [
                {"valid_from": "2024-01-01T00:00:00Z", "valid_to": "2025-03-01T00:30:00Z", "value_inc_vat": 30.0},
                {"valid_from": "2025-03-01T00:30:00Z", "valid_to": "2025-03-01T05:30:00Z", "value_inc_vat": 7.0},
                {"valid_from": "2025-03-01T05:30:00Z", "valid_to": None, "value_inc_vat": 30.0},
            ]
        },
        "GO-1/electricity-tariffs/E-1R-GO-1-C/standing-charges": flat_rates(60.0),
    }
    server.set_client(OctopusClient(api_key="sk_live_SECRET", account_number="A-1", fetch=fake))
    yield fake
    server.set_client(None)


def test_product_code_and_unsupported_tariffs():
    assert t.product_code("E-1R-VAR-22-11-01-C") == "VAR-22-11-01"
    assert t.region_letter("E-1R-VAR-22-11-01-C") == "C"
    with pytest.raises(ValueError):
        t.product_code("E-2R-VAR-22-11-01-C")
    with pytest.raises(ValueError):
        t.product_code("nonsense")


def test_cost_electricity_one_day(api):
    r = server.cost("electricity", "2025-03-01", "2025-03-01")
    assert r["kwh"] == 12.0                      # 48 x 0.25
    assert r["energy_cost_gbp"] == 3.0           # 12 kWh x 25p
    assert r["standing_charge_gbp"] == 0.5
    assert r["total_gbp"] == 3.5
    assert r["notes"] == []


def test_cost_gas_one_day(api):
    r = server.cost("gas", "2025-03-01", "2025-03-01")
    assert r["kwh"] == 24.0
    assert r["total_gbp"] == round(24 * 0.06 + 0.30, 2)


def test_compare_tariff_with_cheap_overnight_band(api):
    r = server.compare_tariff("electricity", "E-1R-GO-1-C", "2025-03-01", "2025-03-01")
    # 10 cheap slots (00:30-05:30) x 0.25 at 7p, 38 slots x 0.25 at 30p, standing 60p
    expected = round(10 * 0.25 * 7 / 100 + 38 * 0.25 * 30 / 100 + 0.60, 2)
    assert r["alternative"]["total_gbp"] == expected
    assert r["difference_gbp"] == round(expected - 3.5, 2)
    assert any("estimate" in n for n in r["notes"])


def test_unpriced_readings_are_reported_not_hidden(api):
    api.routes["VAR-22-11-01/electricity-tariffs/E-1R-VAR-22-11-01-C/standard-unit-rates"] = {"results": []}
    r = server.cost("electricity", "2025-03-01", "2025-03-01")
    assert r["readings_without_a_rate"] == 48
    assert r["notes"]


def test_usage_grouping(api):
    r = server.usage("electricity", "2025-03-01", "2025-03-01", "month")
    assert r["periods"] == [{"period": "2025-03", "kwh": 12.0}]


def test_validation(api):
    with pytest.raises(ValueError):
        server.cost("water", "2025-03-01", "2025-03-02")
    with pytest.raises(ValueError):
        server.cost("gas", "2025-03-05", "2025-03-01")
    with pytest.raises(ValueError):
        server.cost("gas", "2024-01-01", "2025-12-31")
    with pytest.raises(ValueError):
        server.cost("gas", "01/03/2025", "02/03/2025")


def test_account_summary_masks_meter_number(api):
    s = server.account_summary()
    assert s["electricity"]["meter_point_ending"] == "0123"
    assert "1234567890123" not in str(s)
    assert "sk_live_SECRET" not in str(s)


def test_cheapest_window_picks_overnight_band():
    rows = [
        {"valid_from": "2025-03-01T00:00:00Z", "valid_to": "2025-03-01T00:30:00Z", "value_inc_vat": 30},
        {"valid_from": "2025-03-01T00:30:00Z", "valid_to": "2025-03-01T05:30:00Z", "value_inc_vat": 7},
        {"valid_from": "2025-03-01T05:30:00Z", "valid_to": "2025-03-02T00:00:00Z", "value_inc_vat": 30},
    ]
    start = datetime(2025, 3, 1, 0, 0, tzinfo=UTC)
    best = t.cheapest_window(t.RateTable(rows), start, start + timedelta(hours=24), 4)
    assert best["average_unit_rate_p_per_kwh"] == 7.0
    assert best["start"].startswith("2025-03-01T00:30")


def test_cheapest_window_none_when_rates_missing():
    start = datetime(2025, 3, 1, tzinfo=UTC)
    assert t.cheapest_window(t.RateTable([]), start, start + timedelta(hours=6), 2) is None


def test_pagination_refuses_foreign_host():
    def fetch(url, auth):
        return {"results": [], "next": "https://evil.example/steal"}

    with pytest.raises(OctopusError):
        OctopusClient(api_key="k", account_number="A", fetch=fetch).paged("/v1/x/")


def test_http_errors_do_not_leak_key(monkeypatch):
    import urllib.error, urllib.request

    def boom(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 401, "no", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(OctopusError) as e:
        OctopusClient(api_key="sk_live_SECRET", account_number="A").get("/v1/accounts/A/", auth=True)
    assert "SECRET" not in str(e.value) and "401" in str(e.value)


def test_tools_register_with_the_mcp_server():
    names = [x.name for x in asyncio.run(server.mcp.list_tools())]
    assert names == ["account_summary", "usage", "cost", "compare_tariff", "list_tariffs", "cheapest_charging_window"]


def test_list_tariffs_returns_region_codes(api):
    api.routes["/v1/products/?"] = {
        "results": [
            {"code": "GO-1", "display_name": "Octopus Go", "is_variable": True, "is_prepay": False,
             "available_to": None, "brand": "OCTOPUS_ENERGY"},
            {"code": "OLD-1", "display_name": "Old", "is_variable": True, "is_prepay": False,
             "available_to": "2023-01-01T00:00:00Z", "brand": "OCTOPUS_ENERGY"},
        ]
    }
    api.routes["/v1/products/GO-1/"] = {
        "single_register_electricity_tariffs": {"_C": {"direct_debit_monthly": {"code": "E-1R-GO-1-C"}}}
    }
    r = server.list_tariffs("electricity")
    assert r["region_letter"] == "C"
    assert r["tariffs"] == [{"name": "Octopus Go", "tariff_code": "E-1R-GO-1-C", "variable": True}]


def test_cheapest_window_on_flat_tariff_says_so(api):
    r = server.cheapest_charging_window(hours=2, within_hours=6)
    assert r["tariff_code"] == "E-1R-VAR-22-11-01-C"
    assert r["average_unit_rate_p_per_kwh"] == 25.0
    assert "flat rate" in r["note"]
