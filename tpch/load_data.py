#!/usr/bin/env python3
"""Generate and load a small TPC-H-like dataset (deterministic, not official SF)."""
from __future__ import annotations

import argparse
import random
from pathlib import Path

from sqldb.engine import Database

REGIONS = [(0, "AFRICA"), (1, "AMERICA"), (2, "ASIA"), (3, "EUROPE"), (4, "MIDDLE EAST")]
NATIONS = [
    (0, "ALGERIA", 0), (1, "ARGENTINA", 1), (2, "BRAZIL", 1), (3, "CANADA", 1),
    (4, "EGYPT", 4), (5, "ETHIOPIA", 0), (6, "FRANCE", 3), (7, "GERMANY", 3),
    (8, "INDIA", 2), (9, "INDONESIA", 2), (10, "IRAN", 4), (11, "IRAQ", 4),
    (12, "JAPAN", 2), (13, "JORDAN", 4), (14, "KENYA", 0), (15, "MOROCCO", 0),
    (16, "MOZAMBIQUE", 0), (17, "PERU", 1), (18, "CHINA", 2), (19, "ROMANIA", 3),
    (20, "SAUDI ARABIA", 4), (21, "VIETNAM", 2), (22, "RUSSIA", 3), (23, "UNITED KINGDOM", 3),
    (24, "UNITED STATES", 1),
]
SEGMENTS = ["AUTOMOBILE", "BUILDING", "FURNITURE", "HOUSEHOLD", "MACHINERY"]
PRIORITIES = ["1-URGENT", "2-HIGH", "3-MEDIUM", "4-NOT SPECIFIED", "5-LOW"]
SHIPMODES = ["AIR", "RAIL", "ROAD", "SHIP", "TRUCK", "MAIL", "FOB", "REG AIR"]
BRANDS = [f"Brand#{i}" for i in range(1, 6)]
TYPES = ["PROMO BRUSHED STEEL", "MEDIUM ANODIZED BRASS", "STANDARD POLISHED TIN",
         "SMALL PLATED COPPER", "LARGE BRUSHED NICKEL"]
CONTAINERS = ["SM BOX", "LG CASE", "MED BAG", "JUMBO PKG", "WRAP CASE"]


def esc(s: str) -> str:
    return s.replace("'", "''")


def load(db_path: str, scale: int = 1, seed: int = 42):
    rng = random.Random(seed)
    # scale controls sizes roughly like SF but tiny
    n_cust = 50 * scale
    n_supp = 10 * scale
    n_part = 50 * scale
    n_orders = 100 * scale
    lines_per_order = 3

    db = Database(db_path)
    db.execute("LOGIN admin PASSWORD 'admin'")
    schema = Path(__file__).with_name("schema.sql").read_text()
    for stmt in schema.split(";"):
        stmt = stmt.strip()
        if stmt:
            try:
                db.execute(stmt)
            except Exception as e:
                if "already exists" not in str(e).lower():
                    # recreate: drop not implemented cascade; use fresh dir
                    raise

    for rk, name in REGIONS:
        db.execute(f"INSERT INTO region VALUES ({rk}, '{name}', 'region comment')")

    for nk, name, rk in NATIONS:
        db.execute(f"INSERT INTO nation VALUES ({nk}, '{esc(name)}', {rk}, 'nation comment')")

    for i in range(1, n_supp + 1):
        nk = rng.randint(0, 24)
        bal = round(rng.uniform(-100, 10000), 2)
        db.execute(
            f"INSERT INTO supplier VALUES ({i}, 'Supplier#{i:04d}', 'addr {i}', {nk}, "
            f"'11-111-111-1{i:03d}', {bal}, 'supplier comment')"
        )

    for i in range(1, n_part + 1):
        price = round(900 + i * 0.1 + rng.random() * 50, 2)
        db.execute(
            f"INSERT INTO part VALUES ({i}, 'part {i}', 'Manufacturer#{rng.randint(1,5)}', "
            f"'{rng.choice(BRANDS)}', '{rng.choice(TYPES)}', {rng.randint(1,50)}, "
            f"'{rng.choice(CONTAINERS)}', {price}, 'pcmt')"
        )

    for p in range(1, n_part + 1):
        for s in range(1, min(4, n_supp) + 1):
            sk = ((p + s) % n_supp) + 1
            db.execute(
                f"INSERT INTO partsupp VALUES ({p}, {sk}, {rng.randint(1,9999)}, "
                f"{round(rng.uniform(1,1000),2)}, 'ps comment')"
            )

    for i in range(1, n_cust + 1):
        nk = rng.randint(0, 24)
        bal = round(rng.uniform(-999, 9999), 2)
        seg = rng.choice(SEGMENTS)
        db.execute(
            f"INSERT INTO customer VALUES ({i}, 'Customer#{i:04d}', 'addr {i}', {nk}, "
            f"'20-200-200-2{i:03d}', {bal}, '{seg}', 'cust comment')"
        )

    orderkey = 1
    for o in range(1, n_orders + 1):
        ck = rng.randint(1, n_cust)
        year = rng.randint(1992, 1998)
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        odate = f"{year:04d}-{month:02d}-{day:02d}"
        status = rng.choice(["O", "F", "P"])
        total = 0.0
        line_rows = []
        for ln in range(1, lines_per_order + 1):
            pk = rng.randint(1, n_part)
            sk = rng.randint(1, n_supp)
            qty = float(rng.randint(1, 50))
            price = round(rng.uniform(100, 2000), 2)
            disc = round(rng.choice([0.0, 0.02, 0.05, 0.07, 0.1]), 2)
            tax = round(rng.choice([0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08]), 2)
            total += price * (1 - disc)
            rf = rng.choice(["R", "A", "N"])
            ls = rng.choice(["O", "F"])
            ship = f"{year:04d}-{month:02d}-{min(28, day+rng.randint(1,10)):02d}"
            line_rows.append(
                f"({orderkey}, {pk}, {sk}, {ln}, {qty}, {price}, {disc}, {tax}, "
                f"'{rf}', '{ls}', '{ship}', '{odate}', '{ship}', 'DELIVER IN PERSON', "
                f"'{rng.choice(SHIPMODES)}', 'li comment')"
            )
        total = round(total, 2)
        db.execute(
            f"INSERT INTO orders VALUES ({orderkey}, {ck}, '{status}', {total}, '{odate}', "
            f"'{rng.choice(PRIORITIES)}', 'Clerk#{rng.randint(1,100):03d}', 0, 'order comment')"
        )
        for lr in line_rows:
            db.execute(f"INSERT INTO lineitem VALUES {lr}")
        orderkey += 1

    db.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="./tpch_db")
    ap.add_argument("--scale", type=int, default=1)
    args = ap.parse_args()
    # fresh directory
    p = Path(args.db)
    if p.exists():
        import shutil
        shutil.rmtree(p)
    load(args.db, args.scale)
    print(f"Loaded TPC-H-like data into {args.db} (scale={args.scale})")
