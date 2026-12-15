import copy
import json
import math
from pathlib import Path

import pytest

from arfigyelo import client as client_mod
from arfigyelo import collect, stats
from arfigyelo.client import ArfigyeloClient, ArfigyeloError

FIX = Path(__file__).parent / "fixtures" / "cat3_uht_tej_2026-12-14.json"
MILK = json.loads(FIX.read_text(encoding="utf-8"))

CATEGORIES = {"categories": [{"id": 1001, "name": "Tejtermék, sajt, tojás", "categoryNodes": [
    {"id": 2001, "name": "Tej", "categoryNodes": [
        {"id": 3, "name": "UHT tej dobozban, 2,8% zsírtart.", "path": "t/tej/uht_28", "categoryNodes": []}]},
    {"id": 9, "name": "Tehéntúró", "path": "t/turo", "categoryNodes": []}]}]}


def fake_product(i: int) -> dict:
    return {"id": f"T{i:04d}", "name": f"Túró {i}", "unit": "kg", "packaging": "0.25",
            "pricesOfChainStores": [{"name": "Lidl", "priceSameEverywhere": True,
                                     "prices": [{"type": "NORMAL", "amount": 500 + i,
                                                 "unitAmount": 2000 + 4 * i}]}]}


class FakeResponse:
    def __init__(self, payload, status=200, html=False):
        self.status_code = status
        self.text = "<!DOCTYPE html><html>karbantartás</html>" if html else json.dumps(payload)

    def json(self):
        return json.loads(self.text)


class FakeSession:
    """A valódi API viselkedését utánozza: max. 48 termék/lap, néha HTML."""
    PAGE_CAP = 48

    def __init__(self, products_by_cat, html_failures=0):
        self.products_by_cat = products_by_cat
        self.html_failures = html_failures
        self.headers = {}
        self.requests = []

    def get(self, url, params=None, timeout=None):
        self.requests.append((url, params))
        if self.html_failures:
            self.html_failures -= 1
            return FakeResponse(None, html=True)
        path = url.split("/api", 1)[1]
        if path == "/categories":
            return FakeResponse(CATEGORIES)
        if path.startswith("/products-by-category/"):
            cid = int(path.rsplit("/", 1)[1])
            allp = self.products_by_cat.get(cid, [])
            off, lim = int(params["offset"]), min(int(params["limit"]), self.PAGE_CAP)
            return FakeResponse({"products": allp[off:off + lim], "count": len(allp)})
        return FakeResponse({}, status=404)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(client_mod.time, "sleep", lambda s: None)


@pytest.fixture
def loose_limits(monkeypatch):
    monkeypatch.setattr(collect, "MIN_CATEGORIES", 1)
    monkeypatch.setattr(collect, "MIN_PRODUCTS", 1)
    monkeypatch.setattr(collect, "MIN_CHAINS", 1)


def make_client(products_by_cat, html_failures=0):
    return ArfigyeloClient(session=FakeSession(products_by_cat, html_failures))


def test_paging_survives_48_item_server_cap():
    c = make_client({9: [fake_product(i) for i in range(120)]})
    got = list(c.products_by_category(9, page_size=100))
    assert len(got) == 120
    assert len({p["id"] for p in got}) == 120


def test_html_answer_is_retried():
    c = make_client({}, html_failures=2)
    assert c.categories()[0]["name"] == "Tejtermék, sajt, tojás"


def test_gives_up_after_retries():
    c = make_client({}, html_failures=10)
    with pytest.raises(ArfigyeloError):
        c.categories()


def test_collect_then_stats_on_real_milk_data(tmp_path, loose_limits):
    c = make_client({3: MILK["products"], 9: [fake_product(i) for i in range(60)]})
    summary = collect.collect(c, "2026-12-14", tmp_path)
    assert summary["products"] == 19 + 60
    assert summary["rows"] == 26 + 60
    assert (tmp_path / "raw/2026/12/2026-12-14.csv.gz").exists()

    rows = {r["category_id"]: r for r in stats.run("2026-12-14", tmp_path)}
    milk = rows["3"]
    # ugyanazok a számok, mint amit a böngészőben az élő API-ból kiszámoltunk
    assert (milk["min"], milk["p25"], milk["median"], milk["max"]) == (199, 285, 315, 451)
    assert milk["offers"] == 26 and milk["products"] == 19
    assert milk["cheapest_chain"] in {"Spar", "Auchan"}
    assert milk["index"] == 100.0 and milk["change_pct"] == ""


def test_index_ignores_assortment_change(tmp_path, loose_limits):
    turo = [fake_product(i) for i in range(5)]
    collect.collect(make_client({3: MILK["products"], 9: turo}), "2026-12-14", tmp_path)
    stats.run("2026-12-14", tmp_path)

    day2 = copy.deepcopy(MILK["products"])
    # 1) a Riska a Sparban 199 -> 219 Ft (az egyetlen valódi árváltozás)
    riska_spar = day2[0]["pricesOfChainStores"][0]
    assert riska_spar["name"] == "Spar"
    riska_spar["prices"][0].update(amount=219.0, unitAmount=219.0)
    # 2) eltűnik a legdrágább termék (Naszálytej 451) - ez önmagában
    #    lenyomná a mediánt/átlagot, de az indexet nem mozdíthatja
    day2 = [p for p in day2 if p["id"] != "5998207721826"]
    # 3) megjelenik egy új akciós termék - az indexben nincs párja
    new = copy.deepcopy(day2[1]); new["id"] = "NEW1"
    new["pricesOfChainStores"][0]["prices"].append(
        {"type": "DISCOUNTED", "amount": 189.0, "unitAmount": 189.0})
    day2.append(new)

    collect.collect(make_client({3: day2, 9: turo}), "2026-12-15", tmp_path)
    milk = {r["category_id"]: r for r in stats.run("2026-12-15", tmp_path)}["3"]

    assert milk["matched_pairs"] == 25
    expected = (math.exp(math.log(219 / 199) / 25) - 1) * 100
    assert milk["change_pct"] == pytest.approx(expected, abs=1e-3)
    assert milk["index"] == pytest.approx(100 * (1 + expected / 100), abs=1e-3)
    assert milk["min"] == 189                     # az akciós ár számít
    assert milk["discounted_share"] > 0
    assert {r["category_id"]: r for r in stats.run("2026-12-15", tmp_path)}["9"]["change_pct"] == 0


def test_incomplete_day_is_not_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "MIN_CATEGORIES", 1)
    monkeypatch.setattr(collect, "MIN_CHAINS", 1)
    monkeypatch.setattr(collect, "MIN_PRODUCTS", 1000)
    with pytest.raises(SystemExit, match="kevés termék"):
        collect.collect(make_client({3: MILK["products"]}), "2026-12-14", tmp_path)
    assert not list(tmp_path.rglob("*.csv.gz"))


def test_rerun_same_day_is_idempotent(tmp_path, loose_limits):
    c = lambda: make_client({3: MILK["products"], 9: [fake_product(1)]})
    collect.collect(c(), "2026-12-14", tmp_path)
    stats.run("2026-12-14", tmp_path)
    first = (tmp_path / "raw/2026/12/2026-12-14.csv.gz").read_bytes()
    collect.collect(c(), "2026-12-14", tmp_path)
    stats.run("2026-12-14", tmp_path)
    assert (tmp_path / "raw/2026/12/2026-12-14.csv.gz").read_bytes() == first
    lines = (tmp_path / "stats/category_daily.csv").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 + 2


def test_details_explain_the_change(tmp_path, loose_limits):
    turo = [fake_product(i) for i in range(3)]
    collect.collect(make_client({3: MILK["products"], 9: turo}), "2026-12-14", tmp_path)
    stats.run("2026-12-14", tmp_path)
    assert (tmp_path / "stats/details/2026-12-14.csv").read_text(encoding="utf-8").count("\n") == 1  # csak fejléc

    day2 = copy.deepcopy(MILK["products"])
    day2[0]["pricesOfChainStores"][0]["prices"][0].update(amount=219.0, unitAmount=219.0)  # Riska @ Spar
    day2 = [p for p in day2 if p["id"] != "5998207721826"]                              # Naszálytej eltűnik
    new = copy.deepcopy(day2[1]); new["id"] = "NEW1"; new["name"] = "Új tej"
    new["pricesOfChainStores"][0]["prices"].append({"type": "DISCOUNTED", "amount": 189.0, "unitAmount": 189.0})
    day2.append(new)
    collect.collect(make_client({3: day2, 9: turo}), "2026-12-15", tmp_path)
    stats.run("2026-12-15", tmp_path)

    rows = stats.read_csv(tmp_path / "stats/details/2026-12-15.csv")
    milk = [r for r in rows if r["category_id"] == "3"]
    assert [r["status"] for r in milk] == ["changed", "gone", "new"]
    ch, gone, new_r = milk
    assert (ch["chain"], ch["ean"], ch["prev_price"], ch["price"]) == ("Spar", "5998200564338", "199.0", "219.0")
    assert float(ch["change_pct"]) == pytest.approx(10.050, abs=1e-3)
    assert ch["name"] == "Riska UHT tej 2,8% 1 l"
    assert (gone["ean"], gone["prev_price"], gone["price"]) == ("5998207721826", "451.0", "")
    assert (new_r["ean"], new_r["price"], new_r["discounted"]) == ("NEW1", "189.0", "1")
    assert not [r for r in rows if r["category_id"] == "9"]   # változatlan kategória: nincs sor

    # --details-only ugyanazt állítja elő, a statisztikához nem nyúl
    before = (tmp_path / "stats/category_daily.csv").read_bytes()
    (tmp_path / "stats/details/2026-12-15.csv").unlink()
    assert stats.main(["--date", "2026-12-15", "--data-dir", str(tmp_path), "--details-only"]) == 0
    assert stats.read_csv(tmp_path / "stats/details/2026-12-15.csv") == rows
    assert (tmp_path / "stats/category_daily.csv").read_bytes() == before


def test_promotion_change_is_separated_from_list_price(tmp_path, loose_limits):
    """A Penny-brokkoli eset: a normál ár marad, csak az akciós ár nő."""
    def broc(normal_y, disc_y):
        prices = [{"type": "NORMAL", "amount": normal_y / 2, "unitAmount": normal_y}]
        if disc_y:
            prices.append({"type": "DISCOUNTED", "amount": disc_y / 2, "unitAmount": disc_y})
        return prices
    def products(penny, tesco):
        return [{"id": "penny-290", "name": "Brokkoli 500g", "unit": "kg", "packaging": "0.5",
                 "pricesOfChainStores": [{"name": "Penny", "prices": broc(*penny)}]},
                {"id": "8433262103066", "name": "TS BROCCOLI 500 G", "unit": "kg", "packaging": "0.5",
                 "pricesOfChainStores": [{"name": "Tesco", "prices": broc(*tesco)}]}]
    collect.collect(make_client({3: products((1398, 798), (1198, None))}), "2026-12-14", tmp_path)
    stats.run("2026-12-14", tmp_path)
    collect.collect(make_client({3: products((1398, 1198), (1398, None))}), "2026-12-15", tmp_path)
    row = {r["category_id"]: r for r in stats.run("2026-12-15", tmp_path)}["3"]

    eff = (math.exp((math.log(1198 / 798) + math.log(1398 / 1198)) / 2) - 1) * 100
    nor = (math.exp((math.log(1) + math.log(1398 / 1198)) / 2) - 1) * 100
    assert row["change_pct"] == pytest.approx(eff, abs=1e-3)          # fizetendő ár: +32,4%
    assert row["normal_change_pct"] == pytest.approx(nor, abs=1e-3)   # akciók nélkül: csak a Tesco
    assert row["normal_index"] == pytest.approx(100 + nor, abs=1e-3)

    d = {r["chain"]: r for r in stats.read_csv(tmp_path / "stats/details/2026-12-15.csv")}
    assert (d["Penny"]["prev_normal"], d["Penny"]["normal"], d["Penny"]["normal_change_pct"]) == ("1398.0", "1398.0", "0.0")
    assert (d["Penny"]["prev_discounted"], d["Penny"]["discounted"]) == ("1", "1")
    assert float(d["Tesco"]["normal_change_pct"]) == pytest.approx(16.694, abs=1e-3)


def test_old_stats_without_normal_columns_start_a_new_base(tmp_path, loose_limits):
    """Régebbi category_daily.csv (normal_* oszlopok nélkül): az akció nélküli index 100-ról indul."""
    c = lambda: make_client({3: MILK["products"]})
    collect.collect(c(), "2026-12-14", tmp_path)
    stats.run("2026-12-14", tmp_path)
    path = tmp_path / "stats/category_daily.csv"
    rows = stats.read_csv(path)
    for r in rows:
        for k in ("normal_matched_pairs", "normal_change_pct", "normal_index"):
            r.pop(k)
    stats.write_csv(path, [f for f in stats.CAT_FIELDS if not f.startswith("normal_")], rows)
    collect.collect(c(), "2026-12-15", tmp_path)
    row = {r["category_id"]: r for r in stats.run("2026-12-15", tmp_path)}["3"]
    assert row["index"] == 100.0 and row["change_pct"] == 0
    assert row["normal_index"] == 100.0 and row["normal_change_pct"] == ""
