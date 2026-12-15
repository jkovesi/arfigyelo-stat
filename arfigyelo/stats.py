"""Napi kategória-statisztika a nyers árakból.

Három mutatót számol kategóriánként:
  * árszint: min / P25 / medián / P75 / max egységár (Ft/l, Ft/kg, Ft/db)
    - "mennyibe kerül ma egy liter UHT tej?"
  * árindex: láncolt Jevons-index (mértani átlag) csak azokon a (termék, lánc)
    párokon, amelyek az előző mentett napon és ma is szerepelnek
    - a választék változása (kivezetett olcsó termék) nem torzítja.
  * ugyanez akciók nélkül (normal_change_pct, normal_index): csak a normál
    árakkal, így látszik, mennyi a valódi átárazás és mennyi az akciók hatása.

Az "effektív ár" a normál és az akciós egységár közül a kisebb.
A törzsvásárlói (LOYALTY) ár csak --with-loyalty esetén számít bele.

Kimenet:
  data/stats/category_daily.csv
  data/stats/chain_daily.csv
  data/stats/details/ÉÉÉÉ-HH-NN.csv  - a nap részletei: mely ajánlatok ára változott,
                                     melyek tűntek el és melyek újak (az előző mentett naphoz)
Futtatás:  python -m arfigyelo.stats [--date 2026-12-14] [--data-dir data] [--details-only]
"""
from __future__ import annotations

import argparse
import csv
import gzip
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Budapest")

CAT_FIELDS = ["date", "category_id", "category", "unit", "products", "offers",
              "min", "p25", "median", "p75", "max", "mean",
              "cheapest_chain", "cheapest_ean", "discounted_share",
              "loyalty_share", "matched_pairs", "change_pct", "index",
              "prev_date", "normal_matched_pairs", "normal_change_pct", "normal_index"]
CHAIN_FIELDS = ["date", "category_id", "chain", "offers", "min", "median"]
DETAIL_FIELDS = ["date", "prev_date", "category_id", "status", "chain", "ean", "name",
                 "prev_price", "price", "change_pct", "prev_discounted", "discounted",
                 "prev_normal", "normal", "normal_change_pct"]
STATUS_ORDER = {"changed": 0, "gone": 1, "new": 2}


def quantile(values: list[float], q: float) -> float:
    """Lineáris interpoláció (mint a numpy alapértelmezése)."""
    s = sorted(values)
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _num(x: str) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def effective_price(row: dict, with_loyalty: bool = False) -> float | None:
    cands = [_num(row["normal_unit"]), _num(row["discounted_unit"])]
    if with_loyalty:
        cands.append(_num(row["loyalty_unit"]))
    cands = [c for c in cands if c is not None]
    return min(cands) if cands else None


def normal_price(row: dict) -> float | None:
    return _num(row["normal_unit"])


def chained(today: dict[tuple, float], prev: dict[tuple, float],
            prev_index: float | None, first_day: bool):
    """Láncolt Jevons-lépés: (változás %, új index, közös párok száma)."""
    logs = [math.log(p / prev[k]) for k, p in today.items() if k in prev]
    if first_day or prev_index is None:
        return None, 100.0, len(logs)          # első nap (vagy új mutató): bázis
    if not logs:
        return None, prev_index, 0             # nincs közös pár: marad
    ratio = math.exp(sum(logs) / len(logs))
    return (ratio - 1) * 100, prev_index * ratio, len(logs)


def read_raw(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def raw_files(data_dir: Path) -> dict[str, Path]:
    return {p.name.removesuffix(".csv.gz"): p
            for p in sorted((data_dir / "raw").glob("*/*/*.csv.gz"))}


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def r2(x: float) -> float:
    return round(x, 2)


def compute_day(today: list[dict], prev: list[dict] | None,
                prev_index: dict[str, float], categories: dict[str, dict],
                day: str, prev_day: str | None, with_loyalty: bool = False,
                prev_normal_index: dict[str, float] | None = None):
    by_cat: dict[str, list[tuple[dict, float]]] = defaultdict(list)
    for r in today:
        p = effective_price(r, with_loyalty)
        if p is not None:
            by_cat[r["category_id"]].append((r, p))

    def price_map(rows, fn):
        out: dict[str, dict[tuple, float]] = defaultdict(dict)
        for r in rows or []:
            v = fn(r)
            if v is not None:
                out[r["category_id"]][(r["ean"], r["chain"])] = v
        return out

    eff = lambda r: effective_price(r, with_loyalty)
    eff_t, eff_y = price_map(today, eff), price_map(prev, eff)
    nor_t, nor_y = price_map(today, normal_price), price_map(prev, normal_price)
    prev_normal_index = prev_normal_index or {}

    cat_rows, chain_rows = [], []
    for cid in sorted(by_cat, key=int):
        items = by_cat[cid]
        prices = [p for _, p in items]
        cheapest_row, cheapest = min(items, key=lambda t: t[1])

        change, index, matched = chained(eff_t[cid], eff_y.get(cid, {}),
                                         prev_index.get(cid), prev is None)
        n_change, n_index, n_matched = chained(nor_t.get(cid, {}), nor_y.get(cid, {}),
                                               prev_normal_index.get(cid), prev is None)

        units = sorted({r["unit"] for r, _ in items})
        cat_rows.append({
            "date": day, "category_id": cid,
            "category": categories.get(cid, {}).get("name", ""),
            "unit": "/".join(units),
            "products": len({r["ean"] for r, _ in items}),
            "offers": len(items),
            "min": r2(cheapest), "p25": r2(quantile(prices, .25)),
            "median": r2(quantile(prices, .5)), "p75": r2(quantile(prices, .75)),
            "max": r2(max(prices)), "mean": r2(sum(prices) / len(prices)),
            "cheapest_chain": cheapest_row["chain"], "cheapest_ean": cheapest_row["ean"],
            "discounted_share": r2(sum(1 for r, _ in items if _num(r["discounted_unit"])) / len(items)),
            "loyalty_share": r2(sum(1 for r, _ in items if _num(r["loyalty_unit"])) / len(items)),
            "matched_pairs": matched,
            "change_pct": "" if change is None else round(change, 3),
            "index": round(index, 3),
            "prev_date": prev_day or "",
            "normal_matched_pairs": n_matched,
            "normal_change_pct": "" if n_change is None else round(n_change, 3),
            "normal_index": round(n_index, 3),
        })

        per_chain: dict[str, list[float]] = defaultdict(list)
        for r, p in items:
            per_chain[r["chain"]].append(p)
        for chain in sorted(per_chain):
            v = per_chain[chain]
            chain_rows.append({"date": day, "category_id": cid, "chain": chain,
                               "offers": len(v), "min": r2(min(v)),
                               "median": r2(quantile(v, .5))})
    return cat_rows, chain_rows


def compute_details(today: list[dict], prev: list[dict] | None, names: dict[str, str],
                    day: str, prev_day: str | None, with_loyalty: bool = False) -> list[dict]:
    """Ajánlatszintű részletek: ami az árváltozás-számításba és a sorrend
    (P25/medián/P75) mozgásába beleszólt. Változatlan ár nem kerül bele."""
    if prev is None:
        return []

    def index(rows):
        out = {}
        for r in rows:
            p = effective_price(r, with_loyalty)
            if p is not None:
                out[(r["category_id"], r["ean"], r["chain"])] = (p, r)
        return out

    t, y = index(today), index(prev)
    disc = lambda r: int(_num(r["discounted_unit"]) is not None)
    nor = lambda r: "" if normal_price(r) is None else r2(normal_price(r))
    rows = []
    for k in t.keys() | y.keys():
        cid, ean, chain = k
        base = {"date": day, "prev_date": prev_day, "category_id": cid, "chain": chain,
                "ean": ean, "name": names.get(ean, ""), "prev_price": "", "price": "",
                "change_pct": "", "prev_discounted": "", "discounted": "",
                "prev_normal": "", "normal": "", "normal_change_pct": ""}
        if k in t and k in y:
            (p, r), (q, rq) = t[k], y[k]
            n, nq = normal_price(r), normal_price(rq)
            if p == q and n == nq:
                continue
            base.update(status="changed", prev_price=r2(q), price=r2(p),
                        change_pct=round((p / q - 1) * 100, 3),
                        prev_discounted=disc(rq), discounted=disc(r),
                        prev_normal=nor(rq), normal=nor(r),
                        normal_change_pct="" if n is None or nq is None else round((n / nq - 1) * 100, 3))
        elif k in t:
            p, r = t[k]
            base.update(status="new", price=r2(p), discounted=disc(r), normal=nor(r))
        else:
            q, rq = y[k]
            base.update(status="gone", prev_price=r2(q), prev_discounted=disc(rq), prev_normal=nor(rq))
        rows.append(base)
    rows.sort(key=lambda r: (int(r["category_id"]), STATUS_ORDER[r["status"]],
                             -abs(float(r["change_pct"] or 0)), r["chain"], r["ean"]))
    return rows


def write_details(day: str, data_dir: Path, with_loyalty: bool = False) -> int:
    files = raw_files(data_dir)
    if day not in files:
        raise SystemExit(f"Nincs nyers adat erre a napra: {day}")
    earlier = [d for d in files if d < day]
    prev_day = earlier[-1] if earlier else None
    names = {r["ean"]: r["name"] for r in read_csv(data_dir / "products.csv")}
    rows = compute_details(read_raw(files[day]),
                           read_raw(files[prev_day]) if prev_day else None,
                           names, day, prev_day, with_loyalty)
    write_csv(data_dir / "stats" / "details" / f"{day}.csv", DETAIL_FIELDS, rows)
    return len(rows)


def run(day: str, data_dir: Path, with_loyalty: bool = False) -> list[dict]:
    files = raw_files(data_dir)
    if day not in files:
        raise SystemExit(f"Nincs nyers adat erre a napra: {day}")
    earlier = [d for d in files if d < day]
    prev_day = earlier[-1] if earlier else None

    cat_path = data_dir / "stats" / "category_daily.csv"
    chain_path = data_dir / "stats" / "chain_daily.csv"
    old_cat = [r for r in read_csv(cat_path) if r["date"] != day]
    old_chain = [r for r in read_csv(chain_path) if r["date"] != day]

    prev_index = {r["category_id"]: float(r["index"])
                  for r in old_cat if r["date"] == prev_day}
    prev_normal_index = {r["category_id"]: float(r["normal_index"])
                         for r in old_cat if r["date"] == prev_day and r.get("normal_index")}
    categories = {r["id"]: r for r in read_csv(data_dir / "categories.csv")}

    cat_rows, chain_rows = compute_day(
        read_raw(files[day]), read_raw(files[prev_day]) if prev_day else None,
        prev_index, categories, day, prev_day, with_loyalty, prev_normal_index)

    key = lambda r: (r["date"], int(r["category_id"]))
    write_csv(cat_path, CAT_FIELDS, sorted(old_cat + cat_rows, key=key))
    write_csv(chain_path, CHAIN_FIELDS,
              sorted(old_chain + chain_rows, key=lambda r: (*key(r), r["chain"])))
    write_details(day, data_dir, with_loyalty)
    return cat_rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", default=datetime.now(TZ).date().isoformat())
    ap.add_argument("--data-dir", default="data", type=Path)
    ap.add_argument("--with-loyalty", action="store_true",
                    help="a törzsvásárlói ár is számítson az effektív árba")
    ap.add_argument("--details-only", action="store_true",
                    help="csak a napi részletező fájlt készíti el (pl. régebbi napokra utólag)")
    args = ap.parse_args(argv)
    if args.details_only:
        n = write_details(args.date, args.data_dir, args.with_loyalty)
        print(f"{args.date}: {n} részletsor elkészült")
        return 0
    rows = run(args.date, args.data_dir, args.with_loyalty)
    print(f"{args.date}: {len(rows)} kategória statisztikája elkészült")
    return 0


if __name__ == "__main__":
    sys.exit(main())
