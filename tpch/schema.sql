-- TPC-H schema (subset scale-friendly)
CREATE TABLE region (
  r_regionkey INT PRIMARY KEY,
  r_name VARCHAR(25) NOT NULL,
  r_comment VARCHAR(152)
);

CREATE TABLE nation (
  n_nationkey INT PRIMARY KEY,
  n_name VARCHAR(25) NOT NULL,
  n_regionkey INT NOT NULL,
  n_comment VARCHAR(152)
);

CREATE TABLE customer (
  c_custkey INT PRIMARY KEY,
  c_name VARCHAR(25) NOT NULL,
  c_address VARCHAR(40) NOT NULL,
  c_nationkey INT NOT NULL,
  c_phone VARCHAR(15) NOT NULL,
  c_acctbal DOUBLE NOT NULL,
  c_mktsegment VARCHAR(10) NOT NULL,
  c_comment VARCHAR(117)
);

CREATE TABLE supplier (
  s_suppkey INT PRIMARY KEY,
  s_name VARCHAR(25) NOT NULL,
  s_address VARCHAR(40) NOT NULL,
  s_nationkey INT NOT NULL,
  s_phone VARCHAR(15) NOT NULL,
  s_acctbal DOUBLE NOT NULL,
  s_comment VARCHAR(101)
);

CREATE TABLE part (
  p_partkey INT PRIMARY KEY,
  p_name VARCHAR(55) NOT NULL,
  p_mfgr VARCHAR(25) NOT NULL,
  p_brand VARCHAR(10) NOT NULL,
  p_type VARCHAR(25) NOT NULL,
  p_size INT NOT NULL,
  p_container VARCHAR(10) NOT NULL,
  p_retailprice DOUBLE NOT NULL,
  p_comment VARCHAR(23)
);

CREATE TABLE partsupp (
  ps_partkey INT NOT NULL,
  ps_suppkey INT NOT NULL,
  ps_availqty INT NOT NULL,
  ps_supplycost DOUBLE NOT NULL,
  ps_comment VARCHAR(199)
);

CREATE TABLE orders (
  o_orderkey INT PRIMARY KEY,
  o_custkey INT NOT NULL,
  o_orderstatus CHAR(1) NOT NULL,
  o_totalprice DOUBLE NOT NULL,
  o_orderdate VARCHAR(10) NOT NULL,
  o_orderpriority VARCHAR(15) NOT NULL,
  o_clerk VARCHAR(15) NOT NULL,
  o_shippriority INT NOT NULL,
  o_comment VARCHAR(79)
);

CREATE TABLE lineitem (
  l_orderkey INT NOT NULL,
  l_partkey INT NOT NULL,
  l_suppkey INT NOT NULL,
  l_linenumber INT NOT NULL,
  l_quantity DOUBLE NOT NULL,
  l_extendedprice DOUBLE NOT NULL,
  l_discount DOUBLE NOT NULL,
  l_tax DOUBLE NOT NULL,
  l_returnflag CHAR(1) NOT NULL,
  l_linestatus CHAR(1) NOT NULL,
  l_shipdate VARCHAR(10) NOT NULL,
  l_commitdate VARCHAR(10) NOT NULL,
  l_receiptdate VARCHAR(10) NOT NULL,
  l_shipinstruct VARCHAR(25) NOT NULL,
  l_shipmode VARCHAR(10) NOT NULL,
  l_comment VARCHAR(44)
);

CREATE INDEX idx_nation_region ON nation(n_regionkey);
CREATE INDEX idx_customer_nation ON customer(c_nationkey);
CREATE INDEX idx_orders_cust ON orders(o_custkey);
CREATE INDEX idx_orders_date ON orders(o_orderdate);
CREATE INDEX idx_lineitem_order ON lineitem(l_orderkey);
CREATE INDEX idx_lineitem_ship ON lineitem(l_shipdate);
CREATE INDEX idx_partsupp_part ON partsupp(ps_partkey);
CREATE INDEX idx_supplier_nation ON supplier(s_nationkey);
