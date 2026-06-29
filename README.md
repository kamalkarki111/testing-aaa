# SQLDB — A Real SQL Database Engine

A from-scratch **relational SQL database** (not a key-value store) with:

| Component | Implementation |
|-----------|----------------|
| **SQL** | Lexer + recursive-descent parser: `SELECT`, `JOIN` (INNER/LEFT/CROSS), `WHERE`, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT`, aggregates, `INSERT`/`UPDATE`/`DELETE`, `CREATE TABLE`/`INDEX`, transactions |
| **Storage** | 4KB slotted pages, buffer pool (LRU), heap files per table |
| **Indexes** | **B+ trees** (unique & non-unique), range scans, used by the planner |
| **Transactions** | **MVCC** snapshot isolation (`xmin` / `xmax` on rows) |
| **Durability** | **WAL** (write-ahead log) with redo/undo style crash recovery |
| **Optimizer** | Cost-based planner (seq scan vs index scan, nested-loop vs hash join) |
| **Executor** | Volcano-style iterators |
| **Workload** | TPC-H–style schema, data generator, and queries under `tpch/` |

---

## Authentication & RBAC

System **users** table: `username`, `password_hash`, `role` (`admin` | `write` | `read`).

- Passwords are stored **only as Argon2id hashes** (`argon2-cffi`) in `users.json` — never plaintext.
- First open bootstraps **`admin` / `admin`** (change it immediately in real use).
- Every statement requires `LOGIN` unless you set `db.require_auth = False`.

| Role | Permissions |
|------|-------------|
| **read** | `SELECT`, `EXPLAIN`, transaction control |
| **write** | read + `INSERT` / `UPDATE` / `DELETE` |
| **admin** | write + DDL, `CREATE`/`DROP`/`ALTER USER`, `SELECT` from `users` |

```sql
LOGIN admin PASSWORD 'admin';
CREATE USER alice PASSWORD 's3cret' ROLE write;
CREATE USER bob IDENTIFIED BY 'x' ROLE read;
ALTER USER alice PASSWORD 'newpass';
ALTER USER bob ROLE write;
SELECT username, role FROM users;          -- admin only
SELECT password_hash FROM users;          -- Argon2 hashes only
DROP USER bob;
LOGOUT;
```

Direct DML on `users` is blocked; use user DDL. Table name `users` is reserved.

Web UI (http://127.0.0.1:8787) uses the same auth via session cookie after the login form.

---

## Browser UI (Rust server-side)

A full **SQLDB Studio** web UI is implemented in **Rust** (Axum). HTML/CSS are generated on the server in [`webui/src/ui.rs`](webui/src/ui.rs); the Python engine is driven over JSON-lines RPC ([`sqldb/rpc.py`](sqldb/rpc.py)).

```bash
# one-time: build the Rust UI
cd webui
cargo build --release

# run on http://127.0.0.1:8787  (default port)
./target/release/sqldb-webui \
  --project-root .. \
  --db ../webui_db \
  --python ../.venv/bin/python \
  --port 8787
```

Then open **[http://127.0.0.1:8787](http://127.0.0.1:8787)** in your browser: schema sidebar, SQL editor, results table, quick chips, Ctrl/Cmd+Enter to run.

Options: `--host 127.0.0.1`, `--port 8787`, `--db PATH`, `--python PATH`, `--project-root PATH`.

---

## Quick start

```bash
# from repo root
export PYTHONPATH=.

# interactive shell (creates ./mydb)
python -m sqldb ./mydb

# one-shot
python -m sqldb ./mydb -c "CREATE TABLE t (id INT PRIMARY KEY, name TEXT); INSERT INTO t VALUES (1, 'a'); SELECT * FROM t;"

# load TPC-H-like data and run queries
python tpch/load_data.py --db ./tpch_db --scale 1
python -m sqldb ./tpch_db -f tpch/queries.sql

# tests
python -m unittest tests.test_engine -v
```

Install as a package (optional):

```bash
pip install -e .
sqldb ./mydb
```

---

## How to use it (like a normal SQL database)

### Open / create a database

A database is a **directory** (data file + WAL + catalog), not a single opaque blob only:

```
mydb/
  data.db        # page file (heap + B+ tree pages)
  wal.log        # write-ahead log
  catalog.json   # tables, columns, index metadata
```

```python
from sqldb.engine import Database

db = Database("./mydb")
print(db.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)"))
print(db.execute("INSERT INTO users VALUES (1, 'Ada', 36), (2, 'Bob', 29)"))
print(db.execute("SELECT name, age FROM users WHERE age > 30 ORDER BY name"))
db.close()
```

### DDL

```sql
CREATE TABLE lineitem (
  l_orderkey INT NOT NULL,
  l_quantity DOUBLE NOT NULL,
  l_extendedprice DOUBLE NOT NULL,
  l_discount DOUBLE NOT NULL,
  l_shipdate VARCHAR(10) NOT NULL
);

CREATE INDEX idx_lineitem_ship ON lineitem(l_shipdate);
-- PRIMARY KEY columns automatically get a unique B+ tree index
```

### DML & queries

```sql
INSERT INTO users (id, name, age) VALUES (3, 'Cara', 41);
UPDATE users SET age = age + 1 WHERE name = 'Bob';
DELETE FROM users WHERE id = 2;

SELECT u.name, COUNT(*) AS n
FROM users u
JOIN orders o ON u.id = o.user_id
WHERE o.total > 100
GROUP BY u.name
HAVING COUNT(*) > 1
ORDER BY n DESC
LIMIT 10;
```

### Joins

```sql
SELECT c_name, o_orderkey, l_quantity
FROM customer
JOIN orders ON c_custkey = o_custkey
JOIN lineitem ON l_orderkey = o_orderkey
WHERE c_mktsegment = 'BUILDING';
```

Supported: `INNER JOIN` / `JOIN`, `LEFT [OUTER] JOIN`, `CROSS JOIN`, `ON` predicates (equijoins preferred for hash join).

### Transactions (MVCC)

```sql
BEGIN;
UPDATE accounts SET balance = balance - 50 WHERE id = 1;
UPDATE accounts SET balance = balance + 50 WHERE id = 2;
COMMIT;
-- or ROLLBACK;
```

Readers see a **snapshot** of committed data; writers create new row versions (`xmin`/`xmax`). Uncommitted work is invisible to other snapshots and is undone on `ROLLBACK` or crash (via WAL + undo).

### Explain plans (cost-based)

```sql
EXPLAIN SELECT * FROM orders WHERE o_orderkey = 42;
EXPLAIN SELECT n_name, SUM(l_extendedprice * (1 - l_discount))
FROM customer
JOIN orders ON c_custkey = o_custkey
JOIN lineitem ON l_orderkey = o_orderkey
JOIN supplier ON s_suppkey = l_suppkey
JOIN nation ON s_nationkey = n_nationkey
GROUP BY n_name;
```

You will see nodes such as `SeqScan`, `IndexScan`, `NestedLoop`, `HashJoin`, `Aggregate`, `Sort`, `Limit` with **startup/total cost** and **row estimates**.

### CLI meta-commands

| Command | Meaning |
|---------|---------|
| `.tables` | List tables |
| `.schema NAME` | Show columns |
| `.quit` | Exit |

SQL must end with `;`.

---

## Architecture

```
                    ┌─────────────────────────────────────┐
                    │           CLI / Python API          │
                    │         (sqldb.cli / engine)        │
                    └─────────────────┬───────────────────┘
                                      │ SQL text
                    ┌─────────────────▼───────────────────┐
                    │  Lexer  →  Parser  →  AST           │
                    │  (sqldb.sql)                        │
                    └─────────────────┬───────────────────┘
                                      │
              DDL/DML ────────────────┼──────────────── SELECT
                     │                │                      │
                     │                │           ┌──────────▼──────────┐
                     │                │           │  Cost-based Planner │
                     │                │           │  stats + B+ indexes │
                     │                │           │  NL vs Hash join    │
                     │                │           └──────────┬──────────┘
                     │                │                      │ Plan tree
                     │                │           ┌──────────▼──────────┐
                     │                │           │  Volcano Executor   │
                     │                │           │  expr eval, aggs    │
                     ▼                ▼           └──────────┬──────────┘
              ┌──────────────────────────────────────────────▼────────┐
              │              Transaction + MVCC                        │
              │   Snapshot(xid, xmax, active) · visibility on rows     │
              └──────────────────────────┬─────────────────────────────┘
                                         │
              ┌──────────────────────────▼─────────────────────────────┐
              │  Catalog (tables, columns, index roots)                │
              │  Heap files  ·  B+ tree indexes                        │
              └──────────────────────────┬─────────────────────────────┘
                                         │
              ┌──────────────────────────▼─────────────────────────────┐
              │  Buffer pool (LRU)  ·  4KB pages  ·  DiskManager       │
              │  WAL (begin/commit/abort/insert/update/delete)         │
              └────────────────────────────────────────────────────────┘
```

### Layer details

1. **SQL front-end** (`sqldb/sql/`)  
   Tokenizes SQL, builds an AST for statements and expressions (including `AND`/`OR`/`NOT`, comparisons, `BETWEEN`, `LIKE`, `IN`, arithmetic, `COUNT`/`SUM`/`AVG`/`MIN`/`MAX`).

2. **Catalog** (`sqldb/catalog/`)  
   Persistent table/index metadata in `catalog.json`. Maps logical tables to heap root pages and B+ tree root pages. Primary keys get unique indexes automatically.

3. **Storage** (`sqldb/storage/`)  
   - **Pages**: fixed 4096-byte slotted pages (heap or B+ internal/leaf).  
   - **Buffer pool**: pins pages, LRU eviction, dirty flush.  
   - **Heap**: append-oriented table storage with page chains.  
   - **B+ tree**: order-preserving key encoding, leaf sibling links for range scans, node splits, multi-row-id support for non-unique indexes.

4. **WAL** (`sqldb/storage/wal.py`)  
   Every modifying operation appends a log record **before** relying on durable page state for commits. On startup, recovery **redoes** committed records and **undoes** incomplete transactions.

5. **MVCC** (`sqldb/txn/`)  
   Each row version carries `xmin` (creator xid) and `xmax` (deleter xid, or 0). Visibility rules implement snapshot isolation so concurrent readers do not block on writers (single-process engine; locking is simplified).

6. **Planner** (`sqldb/planner/`)  
   Builds a left-deep tree of physical operators. Cost model (PostgreSQL-inspired ratios: seq vs random page cost, CPU per tuple) chooses:
   - **SeqScan** vs **IndexScan** when `col = const` matches an index  
   - **NestedLoop** vs **HashJoin** for equijoins  

7. **Executor** (`sqldb/executor/`)  
   Pull-based iterators implement scans, filters, joins, aggregation, projection, sort, limit, distinct.

### Transaction + recovery flow

```
BEGIN → assign xid, snapshot {xmax, active}, WAL BEGIN
INSERT/UPDATE/DELETE → WAL record + heap/index change + undo log entry
COMMIT → WAL COMMIT + fsync + flush dirty pages → mark xid committed
ROLLBACK / crash → apply undo (or WAL undo pass) → mark aborted
Startup → scan WAL → redo committed → undo in-flight
```

---

## TPC-H style testing

Official TPC-H uses `dbgen`; this repo includes a **compatible schema** and a **deterministic mini generator** so you can exercise multi-join analytics without an external toolchain:

```bash
python tpch/load_data.py --db ./tpch_db --scale 2
python -m sqldb ./tpch_db -f tpch/queries.sql
```

Queries cover **Q1** (group by + many aggregates), **Q3** (3-way join + group/order/limit), **Q5** (6-way join), **Q6** (selective scan + sum), **Q10** (join + group). Automated coverage is in `tests/test_engine.py` (`TPCHTests`).

---

## Project layout

```
sqldb/
  types.py           # SQL types, row serialization, MVCC fields
  engine.py          # Database facade: execute SQL, txn, recovery
  cli.py             # Interactive shell
  sql/               # lexer, parser, AST
  planner/           # cost model + planner
  executor/          # expression eval + operators
  storage/           # pages, buffer, heap, btree, wal
  txn/               # MVCC snapshots, transaction handle
  catalog/           # tables & indexes
tpch/                # schema, loader, sample queries
tests/               # unit + TPC-H integration tests
```

---

## Design notes & limits

This is a **real architectural SQL engine** (parser → optimizer → executor → MVCC storage → WAL), intended for learning, embedding, and benchmarks at modest scale—not a drop-in replacement for PostgreSQL/MySQL.

**Implemented:** relational tables, SQL subset above, B+ indexes, cost-based plan choice, snapshot MVCC, WAL recovery, TPC-H-style queries.

**Simplified vs production RDBMS:** single-process (no network protocol / auth), no full SQL standard (subqueries, window functions, views, triggers), hash join build/probe sides not fully symmetric for all join types, statistics are basic row counts, no parallel query, page checksums minimal.

Those omissions are deliberate so the **core SQL architecture** stays clear and fully functional end-to-end.
