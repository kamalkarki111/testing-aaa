"""Unit and integration tests for SQLDB."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from sqldb.engine import Database
from sqldb.sql.parser import parse_sql
from sqldb.storage.btree import BPlusTree
from sqldb.storage.buffer import DiskManager, BufferPool
from sqldb.storage.page import PT_BTREE_LEAF


class ParserTests(unittest.TestCase):
    def test_select_join_where_group(self):
        sql = """
        SELECT a.id, COUNT(*), SUM(b.x)
        FROM a JOIN b ON a.id = b.aid
        WHERE a.id > 1
        GROUP BY a.id
        HAVING COUNT(*) > 2
        ORDER BY a.id DESC
        LIMIT 5
        """
        stmt = parse_sql(sql)
        self.assertEqual(stmt.from_table.name, "a")
        self.assertEqual(len(stmt.joins), 1)
        self.assertIsNotNone(stmt.where)
        self.assertEqual(len(stmt.group_by), 1)
        self.assertIsNotNone(stmt.having)
        self.assertEqual(stmt.limit, 5)


class BTreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.disk = DiskManager(self.tmp / "t.db")
        self.pool = BufferPool(self.disk, 64)
        page = self.pool.new_page()
        page.init_as(PT_BTREE_LEAF)
        self.root = page.page_id
        self.pool.unpin(self.root, True)
        self.tree = BPlusTree(self.pool, self.root, unique=True)

    def tearDown(self):
        self.disk.close()
        shutil.rmtree(self.tmp)

    def test_insert_search_range(self):
        for i in range(200):
            self.tree.insert(i, i * 10)
        self.assertEqual(self.tree.search(50), [500])
        self.assertEqual(self.tree.search(999), [])
        vals = list(self.tree.range_search(10, 20))
        self.assertEqual(len(vals), 11)
        self.assertEqual(vals[0], (10, 100))


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)
        self.db.execute("LOGIN admin PASSWORD 'admin'")

    def tearDown(self):
        if self.db is not None:
            self.db.close()
        shutil.rmtree(self.tmp)

    def test_ddl_dml_select(self):
        self.db.execute("CREATE TABLE people (id INT PRIMARY KEY, name TEXT, age INT)")
        self.db.execute("INSERT INTO people VALUES (1, 'Alice', 30)")
        self.db.execute("INSERT INTO people VALUES (2, 'Bob', 25)")
        self.db.execute("INSERT INTO people VALUES (3, 'Carol', 30)")
        r = self.db.execute("SELECT name FROM people WHERE age = 30 ORDER BY name")
        self.assertEqual([row[0] for row in r.rows], ["Alice", "Carol"])
        r = self.db.execute("SELECT age, COUNT(*) FROM people GROUP BY age ORDER BY age")
        self.assertEqual(len(r.rows), 2)

    def test_join(self):
        self.db.execute("CREATE TABLE a (id INT PRIMARY KEY, v INT)")
        self.db.execute("CREATE TABLE b (id INT PRIMARY KEY, aid INT, x INT)")
        self.db.execute("INSERT INTO a VALUES (1, 10), (2, 20)")
        self.db.execute("INSERT INTO b VALUES (1, 1, 100), (2, 1, 200), (3, 2, 300)")
        r = self.db.execute(
            "SELECT a.id, SUM(b.x) FROM a JOIN b ON a.id = b.aid GROUP BY a.id ORDER BY a.id"
        )
        self.assertEqual(r.rows[0][1], 300)
        self.assertEqual(r.rows[1][1], 300)

    def test_mvcc_transaction(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, v INT)")
        self.db.execute("INSERT INTO t VALUES (1, 10)")
        self.db.execute("BEGIN")
        self.db.execute("UPDATE t SET v = 99 WHERE id = 1")
        # uncommitted change visible to same txn
        r = self.db.execute("SELECT v FROM t WHERE id = 1")
        self.assertEqual(r.rows[0][0], 99)
        self.db.execute("ROLLBACK")
        r = self.db.execute("SELECT v FROM t WHERE id = 1")
        self.assertEqual(r.rows[0][0], 10)

    def test_wal_recovery(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, v TEXT)")
        self.db.execute("INSERT INTO t VALUES (1, 'hello')")
        self.db.close()
        self.db = None  # tearDown should not close again
        # reopen triggers recovery
        db2 = Database(self.tmp)
        db2.execute("LOGIN admin PASSWORD 'admin'")
        r = db2.execute("SELECT v FROM t WHERE id = 1")
        self.assertEqual(r.rows[0][0], "hello")
        db2.close()

    def test_explain_uses_index(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, v INT)")
        for i in range(50):
            self.db.execute(f"INSERT INTO t VALUES ({i}, {i*2})")
        r = self.db.execute("EXPLAIN SELECT * FROM t WHERE id = 10")
        plan = r.rows[0][0]
        self.assertIn("IndexScan", plan)

    def test_update_delete(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, v INT)")
        self.db.execute("INSERT INTO t VALUES (1, 1), (2, 2), (3, 3)")
        self.db.execute("UPDATE t SET v = v + 1 WHERE id = 2")
        r = self.db.execute("SELECT v FROM t WHERE id = 2")
        self.assertEqual(r.rows[0][0], 3)
        self.db.execute("DELETE FROM t WHERE id = 1")
        r = self.db.execute("SELECT COUNT(*) FROM t")
        self.assertEqual(r.rows[0][0], 2)


class TPCHTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        from tpch.load_data import load
        load(str(cls.tmp), scale=1)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.db = Database(self.tmp)
        self.db.execute("LOGIN admin PASSWORD 'admin'")

    def tearDown(self):
        self.db.close()

    def test_q1(self):
        r = self.db.execute(
            """
            SELECT l_returnflag, l_linestatus, SUM(l_quantity), COUNT(*)
            FROM lineitem
            WHERE l_shipdate <= '1998-12-01'
            GROUP BY l_returnflag, l_linestatus
            ORDER BY l_returnflag, l_linestatus
            """
        )
        self.assertGreater(len(r.rows), 0)
        self.assertIn("Aggregate", r.plan)

    def test_q6(self):
        r = self.db.execute(
            """
            SELECT SUM(l_extendedprice * l_discount) AS revenue
            FROM lineitem
            WHERE l_shipdate >= '1994-01-01'
              AND l_shipdate < '1995-01-01'
              AND l_discount >= 0.05
              AND l_discount <= 0.07
              AND l_quantity < 24
            """
        )
        self.assertEqual(len(r.rows), 1)

    def test_q3_join(self):
        r = self.db.execute(
            """
            SELECT l_orderkey, SUM(l_extendedprice * (1 - l_discount)) AS revenue
            FROM customer
            JOIN orders ON c_custkey = o_custkey
            JOIN lineitem ON l_orderkey = o_orderkey
            WHERE c_mktsegment = 'BUILDING'
            GROUP BY l_orderkey
            ORDER BY revenue DESC
            LIMIT 5
            """
        )
        # may be empty depending on random data segment, just ensure runs
        self.assertIsNotNone(r.rows)
        self.assertTrue("HashJoin" in r.plan or "NestedLoop" in r.plan)

    def test_q5_multi_join(self):
        r = self.db.execute(
            """
            SELECT n_name, SUM(l_extendedprice * (1 - l_discount)) AS revenue
            FROM customer
            JOIN orders ON c_custkey = o_custkey
            JOIN lineitem ON l_orderkey = o_orderkey
            JOIN supplier ON s_suppkey = l_suppkey
            JOIN nation ON s_nationkey = n_nationkey
            JOIN region ON n_regionkey = r_regionkey
            WHERE r_name = 'ASIA'
            GROUP BY n_name
            ORDER BY revenue DESC
            """
        )
        self.assertIsNotNone(r.rows)


if __name__ == "__main__":
    unittest.main()


class ForeignKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)
        self.db.execute("LOGIN admin PASSWORD 'admin'")

    def tearDown(self):
        if self.db is not None:
            self.db.close()
        shutil.rmtree(self.tmp)

    def _schema(self):
        self.db.execute(
            """
            CREATE TABLE customer (
              c_custkey INT PRIMARY KEY,
              c_name TEXT
            )
            """
        )
        self.db.execute(
            """
            CREATE TABLE orders (
              o_orderkey INT PRIMARY KEY,
              o_custkey INT NOT NULL,
              o_totalprice DOUBLE,
              FOREIGN KEY (o_custkey) REFERENCES customer(c_custkey)
                ON DELETE CASCADE ON UPDATE CASCADE
            )
            """
        )

    def test_parse_foreign_key(self):
        from sqldb.sql.parser import parse_sql
        stmt = parse_sql(
            """
            CREATE TABLE orders (
              o_orderkey INT PRIMARY KEY,
              o_custkey INT NOT NULL,
              FOREIGN KEY (o_custkey) REFERENCES customer(c_custkey)
                ON DELETE CASCADE ON UPDATE CASCADE
            )
            """
        )
        self.assertEqual(len(stmt.foreign_keys), 1)
        fk = stmt.foreign_keys[0]
        self.assertEqual(fk.columns, ["o_custkey"])
        self.assertEqual(fk.ref_table, "customer")
        self.assertEqual(fk.ref_columns, ["c_custkey"])
        self.assertEqual(fk.on_delete, "CASCADE")
        self.assertEqual(fk.on_update, "CASCADE")

    def test_referential_integrity_on_insert(self):
        self._schema()
        self.db.execute("INSERT INTO customer VALUES (1, 'Alice')")
        with self.assertRaises(ValueError):
            self.db.execute("INSERT INTO orders VALUES (100, 999, 10.0)")
        self.db.execute("INSERT INTO orders VALUES (100, 1, 10.0)")
        r = self.db.execute("SELECT COUNT(*) FROM orders")
        self.assertEqual(r.rows[0][0], 1)

    def test_delete_customer_cascades_orders(self):
        self._schema()
        self.db.execute("INSERT INTO customer VALUES (1, 'Alice'), (2, 'Bob')")
        self.db.execute(
            "INSERT INTO orders VALUES (100, 1, 10.0), (101, 1, 20.0), (200, 2, 5.0)"
        )
        self.db.execute("BEGIN")
        self.db.lock_mgr.acquisition_log.clear()
        self.db.execute("DELETE FROM customer WHERE c_custkey = 1")
        acquired = [t for xid, t in self.db.lock_mgr.acquisition_log if xid == self.db._txn.xid]
        self.assertEqual(acquired, sorted(acquired))
        self.assertEqual(acquired, ["customer", "orders"])
        self.db.execute("COMMIT")
        # All of Alice's orders must be gone; Bob's remains
        r = self.db.execute("SELECT o_orderkey FROM orders ORDER BY o_orderkey")
        self.assertEqual([row[0] for row in r.rows], [200])
        r = self.db.execute("SELECT COUNT(*) FROM orders WHERE o_custkey = 1")
        self.assertEqual(r.rows[0][0], 0)
        r = self.db.execute("SELECT COUNT(*) FROM customer WHERE c_custkey = 1")
        self.assertEqual(r.rows[0][0], 0)

    def test_update_parent_cascades_to_child(self):
        self._schema()
        self.db.execute("INSERT INTO customer VALUES (1, 'Alice')")
        self.db.execute("INSERT INTO orders VALUES (100, 1, 10.0)")
        self.db.execute("UPDATE customer SET c_custkey = 9 WHERE c_custkey = 1")
        r = self.db.execute("SELECT o_custkey FROM orders WHERE o_orderkey = 100")
        self.assertEqual(r.rows[0][0], 9)

    def test_multi_table_lock_order_stable(self):
        self._schema()
        self.db.execute("INSERT INTO customer VALUES (1, 'A')")
        self.db.execute("INSERT INTO orders VALUES (1, 1, 1.0)")
        self.db.execute("BEGIN")
        self.db.lock_mgr.acquisition_log.clear()
        self.db.execute("DELETE FROM customer WHERE c_custkey = 1")
        acquired = [t for _, t in self.db.lock_mgr.acquisition_log]
        self.assertEqual(acquired, ["customer", "orders"])
        self.db.execute("ROLLBACK")


class SubqueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)
        self.db.execute("LOGIN admin PASSWORD 'admin'")
        self.db.execute(
            "CREATE TABLE customers (id INT PRIMARY KEY, name TEXT, country TEXT)"
        )
        self.db.execute(
            "CREATE TABLE orders (order_id INT PRIMARY KEY, customer_id INT, amount DOUBLE)"
        )
        self.db.execute(
            "INSERT INTO customers VALUES (1, 'Ada', 'DE'), (2, 'Bob', 'US'), (3, 'Cam', 'DE')"
        )
        self.db.execute(
            "INSERT INTO orders VALUES (10, 1, 100.0), (11, 2, 50.0), (12, 3, 75.0), (13, 1, 20.0)"
        )

    def tearDown(self):
        if self.db is not None:
            self.db.close()
        shutil.rmtree(self.tmp)

    def test_in_subquery(self):
        r = self.db.execute(
            """
            SELECT * FROM orders
            WHERE customer_id IN (SELECT id FROM customers WHERE country = 'DE')
            ORDER BY order_id
            """
        )
        self.assertEqual([row[0] for row in r.rows], [10, 12, 13])
        self.assertIn("SemiJoin", r.plan)

    def test_not_in_subquery(self):
        r = self.db.execute(
            """
            SELECT order_id FROM orders
            WHERE customer_id NOT IN (SELECT id FROM customers WHERE country = 'DE')
            ORDER BY order_id
            """
        )
        self.assertEqual([row[0] for row in r.rows], [11])
        self.assertIn("AntiJoin", r.plan)

    def test_exists_correlated(self):
        r = self.db.execute(
            """
            SELECT o.order_id FROM orders o
            WHERE EXISTS (
              SELECT 1 FROM customers c
              WHERE c.id = o.customer_id AND c.country = 'DE'
            )
            ORDER BY o.order_id
            """
        )
        self.assertEqual([row[0] for row in r.rows], [10, 12, 13])
        self.assertIn("SemiJoin", r.plan)

    def test_not_exists_correlated(self):
        r = self.db.execute(
            """
            SELECT o.order_id FROM orders o
            WHERE NOT EXISTS (
              SELECT 1 FROM customers c
              WHERE c.id = o.customer_id AND c.country = 'DE'
            )
            ORDER BY o.order_id
            """
        )
        self.assertEqual([row[0] for row in r.rows], [11])
        self.assertIn("AntiJoin", r.plan)

    def test_subquery_in_from(self):
        r = self.db.execute(
            """
            SELECT t.customer_id, t.cnt FROM (
              SELECT customer_id, COUNT(*) AS cnt FROM orders GROUP BY customer_id
            ) t
            WHERE t.cnt >= 2
            ORDER BY t.customer_id
            """
        )
        self.assertEqual(len(r.rows), 1)
        self.assertEqual(r.rows[0][0], 1)
        self.assertEqual(r.rows[0][1], 2)
        self.assertIn("SubqueryScan", r.plan)

    def test_explain_shows_rewrite(self):
        r = self.db.execute(
            """
            EXPLAIN SELECT * FROM orders
            WHERE customer_id IN (SELECT id FROM customers WHERE country = 'DE')
            """
        )
        plan = r.rows[0][0]
        self.assertIn("SemiJoin", plan)
        self.assertIn("rewrite", plan)


class CheckConstraintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)
        self.db.execute("LOGIN admin PASSWORD 'admin'")
        self.db.execute(
            """
            CREATE TABLE t (
              id INT PRIMARY KEY,
              age INT CHECK (age > 0 AND age < 150),
              status TEXT CHECK (status IN ('active', 'inactive'))
            )
            """
        )

    def tearDown(self):
        if self.db is not None:
            self.db.close()
        shutil.rmtree(self.tmp)

    def test_valid_insert(self):
        self.db.execute("INSERT INTO t VALUES (1, 30, 'active')")
        self.db.execute("INSERT INTO t VALUES (2, 1, 'inactive')")
        r = self.db.execute("SELECT id, age, status FROM t ORDER BY id")
        self.assertEqual(len(r.rows), 2)
        self.assertEqual(r.rows[0], [1, 30, "active"])

    def test_invalid_age_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.db.execute("INSERT INTO t VALUES (1, 0, 'active')")
        self.assertIn("CHECK constraint failed", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.db.execute("INSERT INTO t VALUES (1, 150, 'active')")
        self.assertIn("CHECK constraint failed", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.db.execute("INSERT INTO t VALUES (1, -5, 'active')")
        self.assertIn("CHECK", str(ctx.exception))

    def test_invalid_status_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.db.execute("INSERT INTO t VALUES (1, 25, 'pending')")
        self.assertIn("CHECK constraint failed", str(ctx.exception))
        self.assertIn("status", str(ctx.exception).lower())

    def test_update_valid_and_invalid(self):
        self.db.execute("INSERT INTO t VALUES (1, 30, 'active')")
        self.db.execute("UPDATE t SET age = 40 WHERE id = 1")
        r = self.db.execute("SELECT age FROM t WHERE id = 1")
        self.assertEqual(r.rows[0][0], 40)
        with self.assertRaises(ValueError) as ctx:
            self.db.execute("UPDATE t SET age = 200 WHERE id = 1")
        self.assertIn("CHECK constraint failed", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.db.execute("UPDATE t SET status = 'gone' WHERE id = 1")
        self.assertIn("CHECK constraint failed", str(ctx.exception))
        # row unchanged after failed updates
        r = self.db.execute("SELECT age, status FROM t WHERE id = 1")
        self.assertEqual(r.rows[0], [40, "active"])


class AutoIncrementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)
        self.db.execute("LOGIN admin PASSWORD 'admin'")

    def tearDown(self):
        if self.db is not None:
            self.db.close()
        shutil.rmtree(self.tmp)

    def test_auto_increment_assigns_1_2_3(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY AUTO_INCREMENT, name TEXT)")
        self.db.execute("INSERT INTO t (name) VALUES ('a')")
        self.db.execute("INSERT INTO t (name) VALUES ('b')")
        self.db.execute("INSERT INTO t (name) VALUES ('c')")
        r = self.db.execute("SELECT id, name FROM t ORDER BY id")
        self.assertEqual([row[0] for row in r.rows], [1, 2, 3])
        self.assertEqual([row[1] for row in r.rows], ["a", "b", "c"])

    def test_auto_increment_without_column_list(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY AUTO_INCREMENT, name TEXT)")
        # INSERT without column list supplies only non-auto columns in order
        self.db.execute("INSERT INTO t VALUES ('x')")
        self.db.execute("INSERT INTO t VALUES ('y')")
        r = self.db.execute("SELECT id FROM t ORDER BY id")
        self.assertEqual([row[0] for row in r.rows], [1, 2])

    def test_explicit_id_bumps_sequence(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY AUTO_INCREMENT, name TEXT)")
        self.db.execute("INSERT INTO t (id, name) VALUES (10, 'ten')")
        self.db.execute("INSERT INTO t (name) VALUES ('next')")
        r = self.db.execute("SELECT id FROM t ORDER BY id")
        self.assertEqual([row[0] for row in r.rows], [10, 11])


class AuthRBACTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)

    def tearDown(self):
        if self.db is not None:
            self.db.close()
        shutil.rmtree(self.tmp)

    def test_password_is_argon2_not_plaintext(self):
        from sqldb.auth import verify_password
        rec = self.db.users.get("admin")
        self.assertIsNotNone(rec)
        self.assertNotEqual(rec.password_hash, "admin")
        self.assertTrue(rec.password_hash.startswith("$argon2"))
        self.assertTrue(verify_password(rec.password_hash, "admin"))
        self.assertFalse(verify_password(rec.password_hash, "wrong"))

    def test_login_required(self):
        with self.assertRaises(Exception):
            self.db.execute("SELECT 1")
        self.db.execute("LOGIN admin PASSWORD 'admin'")
        r = self.db.execute("SELECT 1 AS x")
        self.assertEqual(r.rows[0][0], 1)

    def test_roles_read_write_admin(self):
        self.db.execute("LOGIN admin PASSWORD 'admin'")
        self.db.execute("CREATE USER reader PASSWORD 'r1' ROLE read")
        self.db.execute("CREATE USER writer PASSWORD 'w1' ROLE write")
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, v INT)")
        self.db.execute("INSERT INTO t VALUES (1, 10)")
        self.db.execute("LOGOUT")

        self.db.execute("LOGIN reader PASSWORD 'r1'")
        self.assertEqual(self.db.current_role.value, "read")
        self.db.execute("SELECT * FROM t")
        with self.assertRaises(Exception):
            self.db.execute("INSERT INTO t VALUES (2, 20)")
        with self.assertRaises(Exception):
            self.db.execute("CREATE TABLE x (id INT)")
        self.db.execute("LOGOUT")

        self.db.execute("LOGIN writer PASSWORD 'w1'")
        self.db.execute("INSERT INTO t VALUES (2, 20)")
        self.db.execute("UPDATE t SET v = 99 WHERE id = 1")
        with self.assertRaises(Exception):
            self.db.execute("CREATE TABLE x (id INT)")
        with self.assertRaises(Exception):
            self.db.execute("CREATE USER z PASSWORD 'z' ROLE read")
        self.db.execute("LOGOUT")

        self.db.execute("LOGIN admin PASSWORD 'admin'")
        r = self.db.execute("SELECT username, role FROM users ORDER BY username")
        names = [row[0] for row in r.rows]
        self.assertIn("admin", names)
        self.assertIn("reader", names)
        # hashes present and not plaintext
        r = self.db.execute("SELECT password_hash FROM users WHERE username = 'reader'")
        self.assertTrue(r.rows[0][0].startswith("$argon2"))
        self.assertNotEqual(r.rows[0][0], "r1")

    def test_users_json_has_no_plaintext(self):
        import json
        self.db.execute("LOGIN admin PASSWORD 'admin'")
        self.db.execute("CREATE USER bob PASSWORD 'secret123' ROLE write")
        data = json.loads((self.tmp / "users.json").read_text())
        for u in data["users"]:
            self.assertNotIn("password", u)
            self.assertIn("password_hash", u)
            self.assertTrue(u["password_hash"].startswith("$argon2"))
            self.assertNotEqual(u["password_hash"], "secret123")
            self.assertNotEqual(u["password_hash"], "admin")
