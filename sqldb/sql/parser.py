"""Recursive-descent SQL parser."""
from __future__ import annotations

from typing import List, Optional

from .lexer import Lexer, Token, Tok
from . import ast as A


class Parser:
    def __init__(self, text: str):
        self.tokens = Lexer(text).tokenize()
        self.i = 0

    def parse(self) -> A.Statement:
        stmt = self.parse_statement()
        if self._check(Tok.SEMI):
            self._advance()
        if not self._check(Tok.EOF):
            raise SyntaxError(f"Unexpected token {self._peek().value}")
        return stmt

    def parse_script(self) -> List[A.Statement]:
        stmts = []
        while not self._check(Tok.EOF):
            if self._check(Tok.SEMI):
                self._advance()
                continue
            stmts.append(self.parse_statement())
            if self._check(Tok.SEMI):
                self._advance()
        return stmts

    def parse_statement(self) -> A.Statement:
        t = self._peek()
        if t.keyword == "explain":
            self._advance()
            return A.ExplainStmt(self.parse_statement())
        if t.keyword == "select":
            return self.parse_select()
        if t.keyword == "insert":
            return self.parse_insert()
        if t.keyword == "update":
            return self.parse_update()
        if t.keyword == "delete":
            return self.parse_delete()
        if t.keyword == "create":
            return self.parse_create()
        if t.keyword == "drop":
            return self.parse_drop()
        if t.keyword == "alter":
            return self.parse_alter()
        if t.keyword == "login":
            return self.parse_login()
        if t.keyword == "logout":
            self._advance()
            return A.LogoutStmt()
        if t.keyword == "begin":
            self._advance()
            if self._peek().keyword == "transaction":
                self._advance()
            return A.BeginStmt()
        if t.keyword == "commit":
            self._advance()
            return A.CommitStmt()
        if t.keyword == "rollback":
            self._advance()
            return A.RollbackStmt()
        raise SyntaxError(f"Unknown statement starting with {t.value}")

    def parse_select(self) -> A.SelectStmt:
        self._expect_kw("select")
        distinct = False
        if self._peek().keyword == "distinct":
            self._advance()
            distinct = True
        items = self.parse_select_list()
        from_table = None
        joins: List[A.JoinClause] = []
        if self._peek().keyword == "from":
            self._advance()
            from_table = self.parse_table_ref()
            while True:
                jt = self._peek().keyword
                if jt in ("inner", "left", "right", "cross", "join"):
                    joins.append(self.parse_join())
                else:
                    break
        where = None
        if self._peek().keyword == "where":
            self._advance()
            where = self.parse_expr()
        group_by = []
        if self._peek().keyword == "group":
            self._advance()
            self._expect_kw("by")
            group_by = self.parse_expr_list()
        having = None
        if self._peek().keyword == "having":
            self._advance()
            having = self.parse_expr()
        order_by = []
        if self._peek().keyword == "order":
            self._advance()
            self._expect_kw("by")
            order_by = self.parse_order_list()
        limit = None
        offset = None
        if self._peek().keyword == "limit":
            self._advance()
            limit = int(self._expect(Tok.NUMBER).value)
        if self._peek().keyword == "offset":
            self._advance()
            offset = int(self._expect(Tok.NUMBER).value)
        return A.SelectStmt(items, from_table, joins, where, group_by, having, order_by, limit, offset, distinct)

    def parse_select_list(self) -> List[A.SelectItem]:
        items = []
        while True:
            if self._check(Tok.STAR):
                self._advance()
                items.append(A.SelectItem(A.Star()))
            else:
                # table.*
                if self._check(Tok.IDENT) and self._peek_ahead(1).kind == Tok.DOT and self._peek_ahead(2).kind == Tok.STAR:
                    table = self._advance().value
                    self._advance()
                    self._advance()
                    items.append(A.SelectItem(A.Star(table)))
                else:
                    expr = self.parse_expr()
                    alias = None
                    if self._peek().keyword == "as":
                        self._advance()
                        alias = self._expect(Tok.IDENT).value
                    elif self._check(Tok.IDENT) and self._peek().keyword is None:
                        # optional alias without AS
                        # careful: don't consume keywords
                        alias = self._advance().value
                    items.append(A.SelectItem(expr, alias))
            if self._check(Tok.COMMA):
                self._advance()
                continue
            break
        return items

    def parse_table_ref(self) -> A.TableRef:
        # FROM (SELECT ...) [AS] alias
        if self._check(Tok.LPAREN):
            self._advance()
            if self._peek().keyword != "select":
                raise SyntaxError("Expected SELECT in subquery table reference")
            sub = self.parse_select()
            self._expect(Tok.RPAREN)
            alias = None
            if self._peek().keyword == "as":
                self._advance()
                alias = self._expect(Tok.IDENT).value
            elif self._check(Tok.IDENT) and self._peek().keyword is None:
                alias = self._advance().value
            if not alias:
                raise SyntaxError("Subquery in FROM must have an alias")
            return A.TableRef(name=alias, alias=alias, subquery=sub)
        name = self._expect(Tok.IDENT).value
        alias = None
        if self._peek().keyword == "as":
            self._advance()
            alias = self._expect(Tok.IDENT).value
        elif self._check(Tok.IDENT) and self._peek().keyword is None:
            alias = self._advance().value
        return A.TableRef(name, alias)

    def parse_join(self) -> A.JoinClause:
        jt = "INNER"
        kw = self._peek().keyword
        if kw == "cross":
            self._advance()
            self._expect_kw("join")
            table = self.parse_table_ref()
            return A.JoinClause("CROSS", table, None)
        if kw == "left":
            self._advance()
            if self._peek().keyword == "outer":
                self._advance()
            self._expect_kw("join")
            jt = "LEFT"
        elif kw == "right":
            self._advance()
            if self._peek().keyword == "outer":
                self._advance()
            self._expect_kw("join")
            jt = "RIGHT"
        elif kw == "inner":
            self._advance()
            self._expect_kw("join")
            jt = "INNER"
        elif kw == "join":
            self._advance()
            jt = "INNER"
        else:
            raise SyntaxError("Expected JOIN")
        table = self.parse_table_ref()
        on = None
        if self._peek().keyword == "on":
            self._advance()
            on = self.parse_expr()
        return A.JoinClause(jt, table, on)

    def parse_order_list(self) -> List[A.OrderByItem]:
        items = []
        while True:
            expr = self.parse_expr()
            asc = True
            if self._peek().keyword == "asc":
                self._advance()
                asc = True
            elif self._peek().keyword == "desc":
                self._advance()
                asc = False
            items.append(A.OrderByItem(expr, asc))
            if self._check(Tok.COMMA):
                self._advance()
                continue
            break
        return items

    def parse_insert(self) -> A.InsertStmt:
        self._expect_kw("insert")
        self._expect_kw("into")
        table = self._expect(Tok.IDENT).value
        columns = None
        if self._check(Tok.LPAREN):
            self._advance()
            columns = []
            while True:
                columns.append(self._expect(Tok.IDENT).value)
                if self._check(Tok.COMMA):
                    self._advance()
                    continue
                break
            self._expect(Tok.RPAREN)
        self._expect_kw("values")
        rows = []
        while True:
            self._expect(Tok.LPAREN)
            vals = self.parse_expr_list()
            self._expect(Tok.RPAREN)
            rows.append(vals)
            if self._check(Tok.COMMA) and self._peek_ahead(1).kind == Tok.LPAREN:
                self._advance()
                continue
            break
        return A.InsertStmt(table, columns, rows)

    def parse_update(self) -> A.UpdateStmt:
        self._expect_kw("update")
        table = self._expect(Tok.IDENT).value
        self._expect_kw("set")
        assignments = []
        while True:
            col = self._expect(Tok.IDENT).value
            self._expect(Tok.EQ)
            expr = self.parse_expr()
            assignments.append((col, expr))
            if self._check(Tok.COMMA):
                self._advance()
                continue
            break
        where = None
        if self._peek().keyword == "where":
            self._advance()
            where = self.parse_expr()
        return A.UpdateStmt(table, assignments, where)

    def parse_delete(self) -> A.DeleteStmt:
        self._expect_kw("delete")
        self._expect_kw("from")
        table = self._expect(Tok.IDENT).value
        where = None
        if self._peek().keyword == "where":
            self._advance()
            where = self.parse_expr()
        return A.DeleteStmt(table, where)

    def parse_create(self) -> A.Statement:
        self._expect_kw("create")
        if self._peek().keyword == "user":
            return self.parse_create_user()
        unique = False
        if self._peek().keyword == "unique":
            self._advance()
            unique = True
        if self._peek().keyword == "index":
            self._advance()
            name = self._expect(Tok.IDENT).value
            self._expect_kw("on")
            table = self._expect(Tok.IDENT).value
            self._expect(Tok.LPAREN)
            cols = []
            while True:
                cols.append(self._expect(Tok.IDENT).value)
                if self._check(Tok.COMMA):
                    self._advance()
                    continue
                break
            self._expect(Tok.RPAREN)
            return A.CreateIndexStmt(name, table, cols, unique)
        self._expect_kw("table")
        if_not_exists = False
        if self._peek().keyword == "if":
            self._advance()
            self._expect_kw("not")
            self._expect_kw("exists")
            if_not_exists = True
        name = self._expect(Tok.IDENT).value
        self._expect(Tok.LPAREN)
        columns: List[A.ColumnDefAST] = []
        foreign_keys: List[A.ForeignKeyAST] = []
        checks: List[A.CheckConstraintAST] = []
        while True:
            if self._peek().keyword == "primary":
                self._advance()
                self._expect_kw("key")
                self._expect(Tok.LPAREN)
                pk_cols = []
                while True:
                    pk_cols.append(self._expect(Tok.IDENT).value.lower())
                    if self._check(Tok.COMMA):
                        self._advance()
                        continue
                    break
                self._expect(Tok.RPAREN)
                for c in columns:
                    if c.name.lower() in pk_cols:
                        c.primary_key = True
                        c.nullable = False
            elif self._peek().keyword == "foreign":
                foreign_keys.append(self._parse_table_foreign_key())
            elif self._peek().keyword == "check":
                checks.append(A.CheckConstraintAST(self._parse_check_expr()))
            else:
                col_name = self._expect(Tok.IDENT).value
                type_name = self._expect(Tok.IDENT).value
                if self._check(Tok.LPAREN):
                    self._advance()
                    n = self._expect(Tok.NUMBER).value
                    self._expect(Tok.RPAREN)
                    type_name = f"{type_name}({n})"
                # SERIAL is INT PRIMARY KEY AUTO_INCREMENT
                if type_name.lower() == "serial":
                    type_name = "INT"
                    primary_key = True
                    nullable = False
                    auto_increment = True
                else:
                    nullable = True
                    primary_key = False
                    auto_increment = False
                inline_fk: Optional[A.ForeignKeyAST] = None
                col_check: Optional[A.Expr] = None
                while True:
                    kw = self._peek().keyword
                    if kw == "not":
                        self._advance()
                        self._expect_kw("null")
                        nullable = False
                    elif kw == "null":
                        self._advance()
                        nullable = True
                    elif kw == "primary":
                        self._advance()
                        self._expect_kw("key")
                        primary_key = True
                        nullable = False
                    elif kw == "auto_increment":
                        self._advance()
                        auto_increment = True
                        primary_key = True
                        nullable = False
                    elif kw == "check":
                        col_check = self._parse_check_expr()
                    elif kw == "references":
                        inline_fk = self._parse_references([col_name.lower()])
                    else:
                        break
                columns.append(
                    A.ColumnDefAST(
                        col_name,
                        type_name,
                        nullable,
                        primary_key,
                        auto_increment,
                        inline_fk,
                        col_check,
                    )
                )
                if inline_fk is not None:
                    foreign_keys.append(inline_fk)
                if col_check is not None:
                    checks.append(A.CheckConstraintAST(col_check, name=f"check_{col_name.lower()}"))
            if self._check(Tok.COMMA):
                self._advance()
                if self._check(Tok.RPAREN):
                    break
                continue
            break
        self._expect(Tok.RPAREN)
        return A.CreateTableStmt(name, columns, if_not_exists, foreign_keys, checks)

    def _parse_check_expr(self) -> A.Expr:
        self._expect_kw("check")
        self._expect(Tok.LPAREN)
        expr = self.parse_expr()
        self._expect(Tok.RPAREN)
        return expr

    def _parse_table_foreign_key(self) -> A.ForeignKeyAST:
        self._expect_kw("foreign")
        self._expect_kw("key")
        self._expect(Tok.LPAREN)
        cols = []
        while True:
            cols.append(self._expect(Tok.IDENT).value.lower())
            if self._check(Tok.COMMA):
                self._advance()
                continue
            break
        self._expect(Tok.RPAREN)
        return self._parse_references(cols)

    def _parse_references(self, columns: List[str]) -> A.ForeignKeyAST:
        self._expect_kw("references")
        ref_table = self._expect(Tok.IDENT).value
        ref_columns: List[str] = []
        if self._check(Tok.LPAREN):
            self._advance()
            while True:
                ref_columns.append(self._expect(Tok.IDENT).value.lower())
                if self._check(Tok.COMMA):
                    self._advance()
                    continue
                break
            self._expect(Tok.RPAREN)
        else:
            # default to same column names
            ref_columns = list(columns)
        on_delete = "NO ACTION"
        on_update = "NO ACTION"
        while self._peek().keyword == "on":
            self._advance()
            which = self._peek().keyword
            if which not in ("delete", "update"):
                raise SyntaxError("Expected DELETE or UPDATE after ON")
            self._advance()
            action = self._parse_fk_action()
            if which == "delete":
                on_delete = action
            else:
                on_update = action
        return A.ForeignKeyAST(columns, ref_table, ref_columns, on_delete, on_update)

    def _parse_fk_action(self) -> str:
        kw = self._peek().keyword
        if kw == "cascade":
            self._advance()
            return "CASCADE"
        if kw == "restrict":
            self._advance()
            return "RESTRICT"
        if kw == "no":
            self._advance()
            self._expect_kw("action")
            return "NO ACTION"
        raise SyntaxError(f"Unknown foreign key action starting with {self._peek().value}")

    def parse_drop(self) -> A.Statement:
        self._expect_kw("drop")
        if self._peek().keyword == "user":
            self._advance()
            if_exists = False
            if self._peek().keyword == "if":
                self._advance()
                self._expect_kw("exists")
                if_exists = True
            name = self._expect(Tok.IDENT).value
            return A.DropUserStmt(name, if_exists)
        self._expect_kw("table")
        if_exists = False
        if self._peek().keyword == "if":
            self._advance()
            self._expect_kw("exists")
            if_exists = True
        name = self._expect(Tok.IDENT).value
        return A.DropTableStmt(name, if_exists)

    def parse_create_user(self) -> A.CreateUserStmt:
        self._expect_kw("user")
        username = self._expect(Tok.IDENT).value
        # WITH PASSWORD '...' ROLE role  |  IDENTIFIED BY '...' ROLE role
        password = ""
        role = "read"
        if self._peek().keyword == "with":
            self._advance()
        if self._peek().keyword == "identified":
            self._advance()
            self._expect_kw("by")
            password = self._expect(Tok.STRING).value
        elif self._peek().keyword == "password":
            self._advance()
            password = self._expect(Tok.STRING).value
        else:
            raise SyntaxError("Expected PASSWORD or IDENTIFIED BY")
        if self._peek().keyword == "role":
            self._advance()
            role = self._parse_role_name()
        return A.CreateUserStmt(username, password, role)

    def parse_alter(self) -> A.AlterUserStmt:
        self._expect_kw("alter")
        self._expect_kw("user")
        username = self._expect(Tok.IDENT).value
        password = None
        role = None
        while True:
            kw = self._peek().keyword
            if kw == "password" or (kw == "with" and self._peek_ahead(1).keyword == "password"):
                if kw == "with":
                    self._advance()
                self._expect_kw("password")
                password = self._expect(Tok.STRING).value
            elif kw == "identified":
                self._advance()
                self._expect_kw("by")
                password = self._expect(Tok.STRING).value
            elif kw == "role":
                self._advance()
                role = self._parse_role_name()
            else:
                break
        if password is None and role is None:
            raise SyntaxError("ALTER USER requires PASSWORD and/or ROLE")
        return A.AlterUserStmt(username, password, role)

    def parse_login(self) -> A.LoginStmt:
        self._expect_kw("login")
        username = self._expect(Tok.IDENT).value
        if self._peek().keyword == "password":
            self._advance()
            password = self._expect(Tok.STRING).value
        elif self._peek().keyword == "identified":
            self._advance()
            self._expect_kw("by")
            password = self._expect(Tok.STRING).value
        elif self._check(Tok.STRING):
            password = self._advance().value
        else:
            raise SyntaxError("LOGIN requires password")
        return A.LoginStmt(username, password)

    def _parse_role_name(self) -> str:
        t = self._peek()
        if t.keyword in ("admin", "write", "read"):
            return self._advance().keyword
        if t.kind == Tok.IDENT:
            return self._advance().value.lower()
        raise SyntaxError("Expected role admin, write, or read")

    # expressions
    def parse_expr_list(self) -> List[A.Expr]:
        items = [self.parse_expr()]
        while self._check(Tok.COMMA):
            self._advance()
            items.append(self.parse_expr())
        return items

    def parse_expr(self) -> A.Expr:
        return self.parse_or()

    def parse_or(self) -> A.Expr:
        left = self.parse_and()
        while self._peek().keyword == "or":
            self._advance()
            right = self.parse_and()
            left = A.BinaryOp("OR", left, right)
        return left

    def parse_and(self) -> A.Expr:
        left = self.parse_not()
        while self._peek().keyword == "and":
            self._advance()
            right = self.parse_not()
            left = A.BinaryOp("AND", left, right)
        return left

    def parse_not(self) -> A.Expr:
        if self._peek().keyword == "not":
            self._advance()
            # NOT EXISTS (SELECT ...)
            if self._peek().keyword == "exists":
                return self._parse_exists(negated=True)
            # NOT IN handled after left expr in parse_comparison via lookahead — here only prefix NOT
            return A.UnaryOp("NOT", self.parse_not())
        if self._peek().keyword == "exists":
            return self._parse_exists(negated=False)
        return self.parse_comparison()

    def _parse_exists(self, negated: bool) -> A.ExistsExpr:
        self._expect_kw("exists")
        self._expect(Tok.LPAREN)
        sub = self.parse_select()
        self._expect(Tok.RPAREN)
        return A.ExistsExpr(sub, negated=negated)

    def _parse_subselect(self) -> A.SelectStmt:
        self._expect(Tok.LPAREN)
        sub = self.parse_select()
        self._expect(Tok.RPAREN)
        return sub

    def parse_comparison(self) -> A.Expr:
        left = self.parse_add()
        t = self._peek()
        if t.kind in (Tok.EQ, Tok.NEQ, Tok.LT, Tok.GT, Tok.LTE, Tok.GTE):
            op = {Tok.EQ: "=", Tok.NEQ: "!=", Tok.LT: "<", Tok.GT: ">", Tok.LTE: "<=", Tok.GTE: ">="}[t.kind]
            self._advance()
            right = self.parse_add()
            return A.BinaryOp(op, left, right)
        if t.keyword == "is":
            self._advance()
            if self._peek().keyword == "not":
                self._advance()
                self._expect_kw("null")
                return A.UnaryOp("IS NOT NULL", left)
            self._expect_kw("null")
            return A.UnaryOp("IS NULL", left)
        if t.keyword == "like":
            self._advance()
            right = self.parse_add()
            return A.BinaryOp("LIKE", left, right)
        if t.keyword == "between":
            self._advance()
            lo = self.parse_add()
            self._expect_kw("and")
            hi = self.parse_add()
            return A.BinaryOp("AND", A.BinaryOp(">=", left, lo), A.BinaryOp("<=", left, hi))
        # [NOT] IN (SELECT ...) | [NOT] IN (list)
        negated_in = False
        if t.keyword == "not" and self._peek_ahead(1).keyword == "in":
            self._advance()
            negated_in = True
            t = self._peek()
        if t.keyword == "in":
            self._advance()
            self._expect(Tok.LPAREN)
            if self._peek().keyword == "select":
                sub = self.parse_select()
                self._expect(Tok.RPAREN)
                return A.InSubquery(left, sub, negated=negated_in)
            vals = self.parse_expr_list()
            self._expect(Tok.RPAREN)
            node = A.BinaryOp("IN", left, A.FuncCall("__list__", vals))
            if negated_in:
                return A.UnaryOp("NOT", node)
            return node
        return left

    def parse_add(self) -> A.Expr:
        left = self.parse_mul()
        while self._peek().kind in (Tok.PLUS, Tok.MINUS):
            op = self._advance().value
            right = self.parse_mul()
            left = A.BinaryOp(op, left, right)
        return left

    def parse_mul(self) -> A.Expr:
        left = self.parse_unary()
        while self._peek().kind in (Tok.STAR, Tok.SLASH, Tok.PERCENT):
            op = self._advance().value
            right = self.parse_unary()
            left = A.BinaryOp(op, left, right)
        return left

    def parse_unary(self) -> A.Expr:
        if self._peek().kind == Tok.MINUS:
            self._advance()
            return A.UnaryOp("-", self.parse_unary())
        if self._peek().kind == Tok.PLUS:
            self._advance()
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self) -> A.Expr:
        t = self._peek()
        if t.kind == Tok.NUMBER:
            self._advance()
            if "." in t.value:
                return A.Literal(float(t.value))
            return A.Literal(int(t.value))
        if t.kind == Tok.STRING:
            self._advance()
            return A.Literal(t.value)
        if t.keyword == "null":
            self._advance()
            return A.Literal(None)
        if t.keyword == "true":
            self._advance()
            return A.Literal(True)
        if t.keyword == "false":
            self._advance()
            return A.Literal(False)
        if t.kind == Tok.STAR:
            self._advance()
            return A.Star()
        if t.kind == Tok.IDENT:
            # function or column
            name = self._advance().value
            if self._check(Tok.LPAREN):
                self._advance()
                distinct = False
                args = []
                if self._peek().keyword == "distinct":
                    self._advance()
                    distinct = True
                if self._check(Tok.STAR):
                    self._advance()
                    args = [A.Star()]
                elif not self._check(Tok.RPAREN):
                    args = self.parse_expr_list()
                self._expect(Tok.RPAREN)
                return A.FuncCall(name.lower(), args, distinct)
            table = None
            col = name
            if self._check(Tok.DOT):
                self._advance()
                table = name
                col = self._expect(Tok.IDENT).value
            return A.ColumnRef(col, table)
        if t.kind == Tok.LPAREN:
            self._advance()
            if self._peek().keyword == "select":
                sub = self.parse_select()
                self._expect(Tok.RPAREN)
                return A.SubqueryExpr(sub)
            expr = self.parse_expr()
            self._expect(Tok.RPAREN)
            return expr
        raise SyntaxError(f"Unexpected token in expression: {t.value}")

    # token helpers
    def _peek(self) -> Token:
        return self.tokens[self.i]

    def _peek_ahead(self, n: int) -> Token:
        j = self.i + n
        if j >= len(self.tokens):
            return self.tokens[-1]
        return self.tokens[j]

    def _advance(self) -> Token:
        t = self.tokens[self.i]
        self.i += 1
        return t

    def _check(self, kind: Tok) -> bool:
        return self._peek().kind == kind

    def _expect(self, kind: Tok) -> Token:
        if not self._check(kind):
            raise SyntaxError(f"Expected {kind}, got {self._peek().value}")
        return self._advance()

    def _expect_kw(self, kw: str) -> Token:
        t = self._peek()
        if t.keyword != kw:
            raise SyntaxError(f"Expected {kw}, got {t.value}")
        return self._advance()


def parse_sql(text: str) -> A.Statement:
    return Parser(text).parse()


def parse_script(text: str) -> List[A.Statement]:
    return Parser(text).parse_script()
