"""Napi kategória-statisztika a nyers árakból.

Két különböző mutatót számol kategóriánként:
  * árszint: min / P25 / medián / P75 / max egységár (Ft/l, Ft/kg, Ft/db)
    - "mennyibe kerül ma egy liter UHT tej?"
  * árindex: láncolt Jevons-index (mértani átlag) csak azokon a (termék, lánc)
    párokon, amelyek az előző mentett napon és ma is szerepelnek
    - a választék változása (kivezetett olcsó termék) nem torzítja.

Az "effektív ár" a normál és az akciós egységár közül a kisebb.
A törzsvásárlói (LOYALTY) ár csak --with-loyalty esetén számít bele.

Kimenet:
  data/stats/category_daily.csv
  data/stats/chain_daily.csv
Futtatás:  python -m arfigyelo.stats [--date 2026-12-14] [--data-dir data]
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
              "prev_date"]
CHAIN_FIELDS = ["date", "category_id", "chain", "offers", "min", "median"]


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
                day: str, prev_day: str | None, with_loyalty: bool = False):
    by_cat: dict[str, list[tuple[dict, float]]] = defaultdict(list)
    for r in today:
        p = effective_price(r, with_loyalty)
        if p is not None:
            by_cat[r["category_id"]].append((r, p))

    prev_price: dict[tuple, float] = {}
    for r in prev or []:
        p = effective_price(r, with_loyalty)
        if p is not None:
            prev_price[(r["category_id"], r["ean"], r["chain"])] = p

    cat_rows, chain_rows = [], []
    for cid in sorted(by_cat, key=int):
        items = by_cat[cid]
        prices = [p for _, p in items]
        cheapest_row, cheapest = min(items, key=lambda t: t[1])

        logs = []
        for r, p in items:
            q = prev_price.get((cid, r["ean"], r["chain"]))
            if q is not None:
                logs.append(math.log(p / q))
        if prev is None or cid not in prev_index:
            change, index = None, 100.0          # első nap: bázis
        elif logs:
            ratio = math.exp(sum(logs) / len(logs))
            change, index = (ratio - 1) * 100, prev_index[cid] * ratio
        else:
            change, index = None, prev_index[cid]  # nincs közös pár: marad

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
            "matched_pairs": len(logs),
            "change_pct": "" if change is None else round(change, 3),
            "index": round(index, 3),
            "prev_date": prev_day or "",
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
    categories = {r["id"]: r for r in read_csv(data_dir / "categories.csv")}

    cat_rows, chain_rows = compute_day(
        read_raw(files[day]), read_raw(files[prev_day]) if prev_day else None,
        prev_index, categories, day, prev_day, with_loyalty)

    key = lambda r: (r["date"], int(r["category_id"]))
    write_csv(cat_path, CAT_FIELDS, sorted(old_cat + cat_rows, key=key))
    write_csv(chain_path, CHAIN_FIELDS,
              sorted(old_chain + chain_rows, key=lambda r: (*key(r), r["chain"])))
    return cat_rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", default=datetime.now(TZ).date().isoformat())
    ap.add_argument("--data-dir", default="data", type=Path)
    ap.add_argument("--with-loyalty", action="store_true",
                    help="a törzsvásárlói ár is számítson az effektív árba")
    args = ap.parse_args(argv)
    rows = run(args.date, args.data_dir, args.with_loyalty)
    print(f"{args.date}: {len(rows)} kategória statisztikája elkészült")
    return 0


if __name__ == "__main__":
    sys.exit(main())
