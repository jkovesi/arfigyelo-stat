"""Kis kliens az arfigyelo.gvh.hu nyilvános JSON API-jához.

Végpontok (a weboldal saját frontendje ezeket hívja):
  GET /api/categories
  GET /api/chain-stores
  GET /api/products-by-category/{leafId}?limit=&offset=
  GET /api/search?q=&limit=&offset=
  GET /api/product/{ean}
"""
from __future__ import annotations

import logging
import time
from typing import Iterator

import requests

BASE_URL = "https://arfigyelo.gvh.hu/api"
USER_AGENT = "arfigyelo-stat/0.1 (napi kategoria-statisztika; github.com)"

log = logging.getLogger(__name__)


class ArfigyeloError(RuntimeError):
    pass


class ArfigyeloClient:
    def __init__(self, base_url: str = BASE_URL, delay: float = 0.3,
                 retries: int = 4, timeout: float = 30.0,
                 session: requests.Session | None = None):
        self.base_url = base_url.rstrip("/")
        self.delay = delay          # udvarias szünet két hívás között
        self.retries = retries
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT,
                                     "Accept": "application/json"})
        self.calls = 0

    def get(self, path: str, params: dict | None = None) -> dict:
        url = f"{self.base_url}{path}"
        last = ""
        for attempt in range(self.retries):
            if self.calls:
                time.sleep(self.delay)
            self.calls += 1
            try:
                r = self.session.get(url, params=params, timeout=self.timeout)
                text = r.text
                # Az API néha HTML-oldalt ad vissza JSON helyett (karbantartás,
                # túlterhelés) - ezt hibának vesszük és újrapróbáljuk.
                if r.status_code == 200 and text.lstrip().startswith("{"):
                    return r.json()
                last = f"HTTP {r.status_code}, {text[:120]!r}"
            except (requests.RequestException, ValueError) as e:
                last = repr(e)
            wait = 2 * (attempt + 1)
            log.warning("Sikertelen hívás (%s), %s - újra %ss múlva", url, last, wait)
            time.sleep(wait)
        raise ArfigyeloError(f"{url} {params or ''}: {last}")

    def categories(self) -> list[dict]:
        return self.get("/categories")["categories"]

    def chain_stores(self) -> list[dict]:
        return self.get("/chain-stores")["chainStores"]

    def products_by_category(self, category_id: int, page_size: int = 48) -> Iterator[dict]:
        # FIGYELEM: a szerver legfeljebb 48 terméket ad egy lapon, akármekkora
        # limitet kérünk, ezért a ténylegesen kapott darabszámmal lépünk tovább.
        offset = 0
        while True:
            data = self.get(f"/products-by-category/{category_id}",
                            {"limit": page_size, "offset": offset})
            products = data.get("products") or []
            yield from products
            offset += len(products)
            if offset >= int(data.get("count") or 0) or not products:
                break


def leaf_categories(tree: list[dict]) -> list[dict]:
    """A kategóriafa levelei: {id, name, path, top}."""
    out: list[dict] = []

    def walk(node: dict, top: str | None) -> None:
        kids = node.get("categoryNodes") or []
        if not kids:
            out.append({"id": node["id"], "name": node["name"],
                        "path": node.get("path", ""), "top": top or node["name"]})
        for k in kids:
            walk(k, top or node["name"])

    for n in tree:
        walk(n, None)
    return out
