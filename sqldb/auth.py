"""Authentication and role-based access control.

Passwords are stored only as Argon2id hashes (never plaintext).
Roles: admin | write | read
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError


class Role(str, Enum):
    ADMIN = "admin"
    WRITE = "write"
    READ = "read"

    @classmethod
    def parse(cls, value: str) -> "Role":
        v = (value or "").strip().lower()
        for r in cls:
            if r.value == v:
                return r
        raise ValueError(f"invalid role {value!r}; expected admin, write, or read")


# Permission levels (higher includes lower)
_ROLE_RANK = {Role.READ: 1, Role.WRITE: 2, Role.ADMIN: 3}

_ph = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("password must not be empty")
    return _ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not password:
        return False
    try:
        return _ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _ph.check_needs_rehash(password_hash)
    except Exception:
        return False


@dataclass
class UserRecord:
    username: str
    password_hash: str
    role: Role

    def to_meta(self) -> dict:
        return {
            "username": self.username,
            "password_hash": self.password_hash,
            "role": self.role.value,
        }

    @staticmethod
    def from_meta(meta: dict) -> "UserRecord":
        return UserRecord(
            username=meta["username"],
            password_hash=meta["password_hash"],
            role=Role.parse(meta["role"]),
        )


class AuthError(PermissionError):
    pass


class UserStore:
    """Persistent users table (username, password_hash, role) — hashes only on disk."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.users: Dict[str, UserRecord] = {}
        self._load()
        if not self.users:
            # Bootstrap default admin (change password in production)
            self.create_user("admin", "admin", Role.ADMIN)

    def _load(self):
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text())
        for u in data.get("users", []):
            rec = UserRecord.from_meta(u)
            self.users[rec.username.lower()] = rec

    def save(self):
        data = {"users": [u.to_meta() for u in self.users.values()]}
        self.path.write_text(json.dumps(data, indent=2))

    def list_users(self) -> List[UserRecord]:
        return sorted(self.users.values(), key=lambda u: u.username)

    def get(self, username: str) -> Optional[UserRecord]:
        return self.users.get(username.lower())

    def create_user(self, username: str, password: str, role: Role) -> UserRecord:
        key = username.strip().lower()
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", username.strip()):
            raise ValueError("invalid username")
        if key in self.users:
            raise ValueError(f"user already exists: {username}")
        rec = UserRecord(username=username.strip(), password_hash=hash_password(password), role=role)
        self.users[key] = rec
        self.save()
        return rec

    def drop_user(self, username: str):
        key = username.lower()
        if key not in self.users:
            raise ValueError(f"user not found: {username}")
        if key == "admin" and sum(1 for u in self.users.values() if u.role == Role.ADMIN) <= 1:
            raise ValueError("cannot drop the last admin user")
        del self.users[key]
        self.save()

    def set_password(self, username: str, password: str):
        rec = self.get(username)
        if rec is None:
            raise ValueError(f"user not found: {username}")
        rec.password_hash = hash_password(password)
        self.save()

    def set_role(self, username: str, role: Role):
        rec = self.get(username)
        if rec is None:
            raise ValueError(f"user not found: {username}")
        if rec.role == Role.ADMIN and role != Role.ADMIN:
            admins = sum(1 for u in self.users.values() if u.role == Role.ADMIN)
            if admins <= 1:
                raise ValueError("cannot demote the last admin user")
        rec.role = role
        self.save()

    def authenticate(self, username: str, password: str) -> Optional[UserRecord]:
        rec = self.get(username)
        if rec is None:
            return None
        if not verify_password(rec.password_hash, password):
            return None
        if needs_rehash(rec.password_hash):
            rec.password_hash = hash_password(password)
            self.save()
        return rec


def role_allows(role: Role, required: Role) -> bool:
    return _ROLE_RANK[role] >= _ROLE_RANK[required]


# Statement permission requirements
# admin: DDL + user management
# write: DML
# read: SELECT / EXPLAIN
