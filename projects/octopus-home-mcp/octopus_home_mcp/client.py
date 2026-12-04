"""Thin read-only client for the Octopus Energy REST API."""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable

from .tariffs import product_code

BASE = "https://api.octopus.energy"
MAX_PAGES = 60


class OctopusError(Exception):
    """Raised with a message that is safe to show (never contains the API key)."""


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class OctopusClient:
    def __init__(self, api_key=None, account_number=None, fetch: Callable[[str, bool], dict] | None = None):
        self.api_key = api_key or os.environ.get("OCTOPUS_API_KEY", "")
        self.account_number = account_number or os.environ.get("OCTOPUS_ACCOUNT_NUMBER", "")
        self._fetch = fetch or self._http_get

    # -- transport ---------------------------------------------------------
    def _http_get(self, url: str, auth: bool) -> dict:
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        if auth:
            if not self.api_key:
                raise OctopusError("OCTOPUS_API_KEY is not set")
            token = base64.b64encode(f"{self.api_key}:".encode()).decode()
            request.add_header("Authorization", f"Basic {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            raise OctopusError(f"Octopus API returned HTTP {e.code} for {urllib.parse.urlsplit(url).path}") from None
        except (urllib.error.URLError, TimeoutError):
            raise OctopusError("Could not reach the Octopus API") from None

    def get(self, path: str, params: dict | None = None, auth: bool = False) -> dict:
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return self._fetch(url, auth)

    def paged(self, path: str, params: dict | None = None, auth: bool = False) -> list[dict]:
        page = self.get(path, params, auth)
        rows = list(page.get("results", []))
        pages = 1
        while page.get("next"):
            nxt = page["next"]
            # Never send credentials anywhere except the Octopus API.
            if not nxt.startswith(BASE + "/"):
                raise OctopusError("Refusing to follow a pagination link to another host")
            if pages >= MAX_PAGES:
                raise OctopusError("Too much data requested; try a shorter date range")
            page = self._fetch(nxt, auth)
            rows.extend(page.get("results", []))
            pages += 1
        return rows

    # -- account -----------------------------------------------------------
    def meters(self) -> dict:
        """Return {'electricity': {...}, 'gas': {...}} for the current property."""
        if not self.account_number:
            raise OctopusError("OCTOPUS_ACCOUNT_NUMBER is not set")
        account = self.get(f"/v1/accounts/{self.account_number}/", auth=True)
        found: dict = {}
        for prop in account.get("properties", []):
            if prop.get("moved_out_at"):
                continue
            for fuel, key, ident in (
                ("electricity", "electricity_meter_points", "mpan"),
                ("gas", "gas_meter_points", "mprn"),
            ):
                for point in prop.get(key, []):
                    if point.get("is_export") or fuel in found:
                        continue
                    meter_list = point.get("meters") or []
                    if not meter_list:
                        continue
                    found[fuel] = {
                        "id": point[ident],
                        "serial": meter_list[-1]["serial_number"],
                        "agreements": point.get("agreements", []),
                    }
        if not found:
            raise OctopusError("No active meters found on the account")
        return found

    # -- data --------------------------------------------------------------
    def consumption(self, fuel: str, meter: dict, start: datetime, end: datetime) -> list[dict]:
        kind = "electricity" if fuel == "electricity" else "gas"
        path = f"/v1/{kind}-meter-points/{meter['id']}/meters/{meter['serial']}/consumption/"
        return self.paged(
            path,
            {"period_from": _iso(start), "period_to": _iso(end), "page_size": 25000, "order_by": "period"},
            auth=True,
        )

    def rates(self, fuel: str, tariff_code: str, kind: str, start: datetime, end: datetime) -> list[dict]:
        """kind is 'standard-unit-rates' or 'standing-charges'. Public data, no key needed."""
        word = "electricity" if fuel == "electricity" else "gas"
        path = f"/v1/products/{product_code(tariff_code)}/{word}-tariffs/{tariff_code}/{kind}/"
        return self.paged(path, {"period_from": _iso(start), "period_to": _iso(end), "page_size": 1500})

    def current_products(self) -> list[dict]:
        return self.paged("/v1/products/", {"is_business": "false", "page_size": 100})

    def product(self, code: str) -> dict:
        return self.get(f"/v1/products/{code}/")
