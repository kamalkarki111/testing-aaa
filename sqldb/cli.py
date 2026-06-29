#!/usr/bin/env python3
"""Interactive SQL CLI for the database engine."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqldb.engine import Database


BANNER = """
╔══════════════════════════════════════════════════════════╗
║  SQLDB — SQL engine with B+Tree, MVCC, WAL, cost planner ║
║  Commands: .help  .tables  .quit  .open PATH  .explain  ║
╚══════════════════════════════════════════════════════════╝
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description="SQLDB interactive shell")
    ap.add_argument("database", nargs="?", default="./sqldb_data", help="Database directory")
    ap.add_argument("-c", "--command", help="Run single SQL command and exit")
    ap.add_argument("-f", "--file", help="Execute SQL file")
    args = ap.parse_args(argv)

    db = Database(args.database)
    try:
        if args.command:
            print(db.execute(args.command))
            return 0
        if args.file:
            text = Path(args.file).read_text()
            for stmt in text.split(";"):
                stmt = stmt.strip()
                if stmt:
                    print(db.execute(stmt))
                    print()
            return 0
        print(BANNER)
        print(f"Connected to {Path(args.database).resolve()}")
        buf = []
        while True:
            try:
                prompt = "sql> " if not buf else "...> "
                line = input(prompt)
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line and not buf:
                continue
            if not buf and line.startswith("."):
                cmd = line.strip().lower()
                if cmd in (".quit", ".exit", ".q"):
                    break
                if cmd == ".help":
                    print("Enter SQL terminated by ';'. Meta: .tables .quit .schema TABLE")
                elif cmd == ".tables":
                    for t in db.catalog.tables:
                        print(t)
                elif cmd.startswith(".schema"):
                    parts = line.split()
                    if len(parts) < 2:
                        print("Usage: .schema TABLE")
                    else:
                        t = db.catalog.get_table(parts[1])
                        for c in t.schema.columns:
                            print(f"  {c.name} {c.sql_type.name}")
                else:
                    print("Unknown meta command")
                continue
            buf.append(line)
            text = "\n".join(buf)
            if ";" not in text:
                continue
            # execute complete statements
            while ";" in text:
                stmt, text = text.split(";", 1)
                stmt = stmt.strip()
                if stmt:
                    try:
                        result = db.execute(stmt)
                        print(result)
                    except Exception as e:
                        print(f"ERROR: {e}", file=sys.stderr)
            buf = [text] if text.strip() else []
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
