"""SQL lexer."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import List, Optional


class Tok(Enum):
    IDENT = auto()
    NUMBER = auto()
    STRING = auto()
    COMMA = auto()
    LPAREN = auto()
    RPAREN = auto()
    DOT = auto()
    STAR = auto()
    SEMI = auto()
    EQ = auto()
    NEQ = auto()
    LT = auto()
    GT = auto()
    LTE = auto()
    GTE = auto()
    PLUS = auto()
    MINUS = auto()
    SLASH = auto()
    PERCENT = auto()
    EOF = auto()
    # keywords filled as IDENT with kw flag


KEYWORDS = {
    "select", "from", "where", "join", "inner", "left", "right", "outer", "cross",
    "on", "and", "or", "not", "in", "is", "null", "as", "group", "by", "having",
    "order", "asc", "desc", "limit", "offset", "insert", "into", "values", "update",
    "set", "delete", "create", "table", "index", "unique", "drop", "primary", "key",
    "if", "exists", "not", "null", "begin", "commit", "rollback", "transaction",
    "explain", "distinct", "count", "sum", "avg", "min", "max", "true", "false",
    "between", "like", "foreign", "references", "cascade", "restrict", "action",
    "no", "exists", "user", "password", "role", "login", "logout", "with",
    "admin", "write", "read", "alter", "identified", "auto_increment",
    "serial", "check",
}


@dataclass
class Token:
    kind: Tok
    value: str
    pos: int
    keyword: Optional[str] = None


class Lexer:
    def __init__(self, text: str):
        self.text = text
        self.n = len(text)
        self.i = 0

    def tokenize(self) -> List[Token]:
        tokens = []
        while True:
            t = self._next()
            tokens.append(t)
            if t.kind == Tok.EOF:
                break
        return tokens

    def _peek(self) -> str:
        return self.text[self.i] if self.i < self.n else ""

    def _next(self) -> Token:
        while self.i < self.n and self.text[self.i].isspace():
            self.i += 1
        if self.i >= self.n:
            return Token(Tok.EOF, "", self.i)
        # comments --
        if self.text.startswith("--", self.i):
            while self.i < self.n and self.text[self.i] != "\n":
                self.i += 1
            return self._next()
        pos = self.i
        c = self.text[self.i]
        # string
        if c in ("'", '"'):
            quote = c
            self.i += 1
            buf = []
            while self.i < self.n:
                if self.text[self.i] == quote:
                    if self.i + 1 < self.n and self.text[self.i + 1] == quote:
                        buf.append(quote)
                        self.i += 2
                        continue
                    self.i += 1
                    break
                buf.append(self.text[self.i])
                self.i += 1
            return Token(Tok.STRING, "".join(buf), pos)
        # number
        if c.isdigit() or (c == "." and self.i + 1 < self.n and self.text[self.i + 1].isdigit()):
            start = self.i
            self.i += 1
            while self.i < self.n and (self.text[self.i].isdigit() or self.text[self.i] == "."):
                self.i += 1
            return Token(Tok.NUMBER, self.text[start:self.i], pos)
        # ident / keyword
        if c.isalpha() or c == "_":
            start = self.i
            self.i += 1
            while self.i < self.n and (self.text[self.i].isalnum() or self.text[self.i] == "_"):
                self.i += 1
            word = self.text[start:self.i]
            low = word.lower()
            if low in KEYWORDS:
                return Token(Tok.IDENT, word, pos, keyword=low)
            return Token(Tok.IDENT, word, pos)
        # operators
        two = self.text[self.i:self.i + 2]
        mapping2 = {"<>": Tok.NEQ, "!=": Tok.NEQ, "<=": Tok.LTE, ">=": Tok.GTE}
        if two in mapping2:
            self.i += 2
            return Token(mapping2[two], two, pos)
        mapping1 = {
            ",": Tok.COMMA, "(": Tok.LPAREN, ")": Tok.RPAREN, ".": Tok.DOT,
            "*": Tok.STAR, ";": Tok.SEMI, "=": Tok.EQ, "<": Tok.LT, ">": Tok.GT,
            "+": Tok.PLUS, "-": Tok.MINUS, "/": Tok.SLASH, "%": Tok.PERCENT,
        }
        if c in mapping1:
            self.i += 1
            return Token(mapping1[c], c, pos)
        raise SyntaxError(f"Unexpected character {c!r} at {pos}")
