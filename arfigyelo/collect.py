"""Napi gyűjtés: mind a ~160 levélkategória összes termékének láncszintű árai.

Kimenet:
  data/raw/ÉÉÉÉ/HH/ÉÉÉÉ-HH-NN.csv.gz  - egy sor = (EAN, lánc) aznapi árai
  data/products.csv                   - terméktörzs (név, egység, kategória, első megjelenés)
  data/categories.csv                 - kategórialista

Futtatás:  python -m arfigyelo.collect [--date 2026-12-14] [--data-dir data]
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import logging
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .client import ArfigyeloClient, leaf_categories

TZ = ZoneInfo("Europe/Budapest")
log = logging.getLogger("collect")

RAW_FIELDS = ["date", "ean", "chain", "category_id", "unit", "packaging",
              "normal", "normal_unit", "discounted", "discounted_unit",
              "loyalty", "loyalty_unit", "same_everywhere"]
# Nincs "last_seen": az minden nap minden sort átírna (nagy git-diff);
# az utolsó előfordulás a nyers napi fájlokból kiolvasható.
PRODUCT_FIELDS = ["ean", "name", "unit", "packaging", "category_id", "first_seen"]

# Épség-ellenőrzés: ha ennél kevesebb jön, inkább elbukik a futás,
# mint hogy hiányos napot mentsen (és a hiányból "áremelkedés" legyen).
MIN_CATEGORIES = 140
MIN_PRODUCTS = 8000
MIN_CHAINS = 6


def price_rows(product: dict, category_id: int, day: str) -> list[dict]:
    rows = []
    for chain in product.get("pricesOfChainStores") or []:
        by_type = {p["type"]: p for p in chain.get("prices") or []}
        if not by_type:
            continue

        def pick(t: str, key: str):
            p = by_type.get(t)
            return "" if p is None or p.get(key) is None else p[key]

        rows.append({
            "date": day,
            "ean": product["id"],
            "chain": chain["name"],
            "category_id": category_id,
            "unit": product.get("unit") or "",
            "packaging": product.get("packaging") or "",
            "normal": pick("NORMAL", "amount"),
            "normal_unit": pick("NORMAL", "unitAmount"),
            "discounted": pick("DISCOUNTED", "amount"),
            "discounted_unit": pick("DISCOUNTED", "unitAmount"),
            "loyalty": pick("LOYALTY", "amount"),
            "loyalty_unit": pick("LOYALTY", "unitAmount"),
            "same_everywhere": int(bool(chain.get("priceSameEverywhere"))),
        })
    return rows


def raw_path(data_dir: Path, day: str) -> Path:
    y, m, _ = day.split("-")
    return data_dir / "raw" / y / m / f"{day}.csv.gz"


def write_csv_gz(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    # mtime=0: azonos tartalomból bájtra azonos fájl (kisebb git-diff, újrafuttatható)
    with open(path, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as gz:
        gz.write(buf.getvalue().encode("utf-8"))


def update_products(path: Path, seen: dict[str, dict], day: str) -> None:
    existing: dict[str, dict] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            existing = {r["ean"]: r for r in csv.DictReader(f)}
    for ean, p in seen.items():
        row = existing.get(ean) or {"ean": ean, "first_seen": day}
        row.update(name=p["name"], unit=p["unit"], packaging=p["packaging"],
                   category_id=p["category_id"])
        existing[ean] = row
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=PRODUCT_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(existing.values(), key=lambda r: r["ean"]))


def collect(client: ArfigyeloClient, day: str, data_dir: Path) -> dict:
    leaves = leaf_categories(client.categories())
    rows: list[dict] = []
    seen: dict[str, dict] = {}
    keys: set[tuple] = set()
    for i, cat in enumerate(leaves, 1):
        n = 0
        for p in client.products_by_category(cat["id"]):
            n += 1
            seen[p["id"]] = {"name": (p.get("name") or "").strip(),
                             "unit": p.get("unit") or "",
                             "packaging": p.get("packaging") or "",
                             "category_id": cat["id"]}
            for r in price_rows(p, cat["id"], day):
                k = (r["ean"], r["chain"], r["category_id"])
                if k not in keys:          # lapozás közbeni ismétlődés ellen
                    keys.add(k)
                    rows.append(r)
        log.info("[%3d/%d] %s: %d termék", i, len(leaves), cat["name"], n)

    chains = {r["chain"] for r in rows}
    summary = {"date": day, "categories": len(leaves), "products": len(seen),
               "rows": len(rows), "chains": sorted(chains), "api_calls": client.calls}
    problems = []
    if len(leaves) < MIN_CATEGORIES:
        problems.append(f"kevés kategória: {len(leaves)}")
    if len(seen) < MIN_PRODUCTS:
        problems.append(f"kevés termék: {len(seen)}")
    if len(chains) < MIN_CHAINS:
        problems.append(f"kevés lánc: {sorted(chains)}")
    if problems:
        raise SystemExit("Hiányos adat, nem mentem: " + "; ".join(problems))

    rows.sort(key=lambda r: (r["category_id"], r["ean"], r["chain"]))
    write_csv_gz(raw_path(data_dir, day), RAW_FIELDS, rows)
    update_products(data_dir / "products.csv", seen, day)
    with open(data_dir / "categories.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["id", "top", "name", "path"], lineterminator="\n")
        w.writeheader()
        w.writerows(leaves)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", default=datetime.now(TZ).date().isoformat(),
                    help="a mentett nap (alapból a mai budapesti dátum)")
    ap.add_argument("--data-dir", default="data", type=Path)
    ap.add_argument("--delay", default=0.3, type=float, help="szünet két hívás között (s)")
    args = ap.parse_args(argv)
    date.fromisoformat(args.date)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    summary = collect(ArfigyeloClient(delay=args.delay), args.date, args.data_dir)
    log.info("Kész: %s", summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
