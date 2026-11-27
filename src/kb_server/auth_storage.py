"""Dedicated SQLite repository for IAM (users & auth_tokens), owned exclusively by kb-server."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from pathlib import Path
import secrets
from typing import Any, Optional
import uuid

import aiosqlite

TOKEN_TTL_DAYS = 30

INITIAL_FAMILY_USERS: list[tuple[str, str, str, str]] = [
    # (username, display_name, role, initial_password)
    ("willis", "爸爸", "admin", "123456"),
    ("nami", "妈妈", "member", "123456"),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str) -> str:
    """Hash password with stdlib scrypt + random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify password against stored scrypt hash in constant time."""
    try:
        scheme, salt_hex, hash_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def _public_user(row: Any) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": d["id"],
        "username": d["username"],
        "display_name": d["display_name"],
        "role": d["role"],
        "is_active": bool(d["is_active"]),
        "must_change_password": bool(d["must_change_password"]),
        "last_login_at": d.get("last_login_at") or "",
        "created_at": d.get("created_at") or "",
    }


class AuthStorage:
    """SQLite repository for family accounts and auth tokens (data/server/auth.db)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def initialize(self) -> None:
        """Open connection, create schema tables, and seed initial family accounts if empty."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                is_active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 1,
                last_login_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_tokens (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )

        cur = await self._conn.execute("SELECT COUNT(*) AS cnt FROM users")
        row = await cur.fetchone()
        if row is not None and int(row["cnt"]) == 0:
            now = _now_iso()
            for username, display_name, role, pwd in INITIAL_FAMILY_USERS:
                uid = f"usr-{uuid.uuid4().hex[:10]}"
                await self._conn.execute(
                    """
                    INSERT INTO users (id, username, display_name, password_hash, role, is_active, must_change_password, last_login_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, 1, '', ?)
                    """,
                    (uid, username, display_name, hash_password(pwd), role, now),
                )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("AuthStorage is not initialized")
        return self._conn

    async def authenticate(self, username: str, password: str) -> Optional[tuple[dict[str, Any], str]]:
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT * FROM users WHERE lower(username) = lower(?)",
            (username.strip(),),
        )
        row = await cur.fetchone()
        if row is None or not bool(row["is_active"]):
            return None
        if not verify_password(password, row["password_hash"]):
            return None

        now = datetime.now(timezone.utc)
        token = secrets.token_urlsafe(32)
        expires = (now + timedelta(days=TOKEN_TTL_DAYS)).isoformat()
        await conn.execute(
            "INSERT INTO auth_tokens (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (token, row["id"], expires, now.isoformat()),
        )
        await conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (now.isoformat(), row["id"]),
        )
        await conn.commit()

        cur2 = await conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],))
        return _public_user(await cur2.fetchone()), token

    async def get_user_by_token(self, token: str) -> Optional[dict[str, Any]]:
        if not token:
            return None
        conn = self._require_conn()
        cur = await conn.execute(
            """
            SELECT u.*, t.expires_at
            FROM auth_tokens t
            JOIN users u ON u.id = t.user_id
            WHERE t.token = ?
            """,
            (token,),
        )
        row = await cur.fetchone()
        if row is None or not bool(row["is_active"]):
            return None
        try:
            exp = datetime.fromisoformat(row["expires_at"])
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > exp:
                await conn.execute("DELETE FROM auth_tokens WHERE token = ?", (token,))
                await conn.commit()
                return None
        except ValueError:
            return None
        return _public_user(row)

    async def revoke_token(self, token: str) -> None:
        conn = self._require_conn()
        await conn.execute("DELETE FROM auth_tokens WHERE token = ?", (token,))
        await conn.commit()

    async def change_password(self, user_id: str, old_password: str, new_password: str) -> dict[str, Any]:
        if len(new_password) < 6:
            raise ValueError("新密码长度至少为 6 位")
        if new_password == old_password:
            raise ValueError("新密码不能与原密码相同")
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = await cur.fetchone()
        if row is None:
            raise ValueError("用户不存在")
        if not verify_password(old_password, row["password_hash"]):
            raise ValueError("原密码不正确")

        await conn.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
            (hash_password(new_password), user_id),
        )
        await conn.commit()
        cur2 = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        return _public_user(await cur2.fetchone())

    async def list_users(self) -> list[dict[str, Any]]:
        conn = self._require_conn()
        cur = await conn.execute(
            """
            SELECT * FROM users
            ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, created_at ASC
            """
        )
        return [_public_user(r) for r in await cur.fetchall()]

    async def create_user(
        self,
        *,
        username: str,
        display_name: str,
        password: str,
        role: str = "member",
        must_change_password: bool = True,
    ) -> dict[str, Any]:
        uname = username.strip()
        if len(uname) < 2 or len(uname) > 32:
            raise ValueError("用户名长度需在 2~32 个字符之间")
        if len(password) < 6:
            raise ValueError("初始密码长度至少为 6 位")
        if role not in ("admin", "member"):
            raise ValueError("角色仅限 admin 或 member")

        conn = self._require_conn()
        cur = await conn.execute("SELECT id FROM users WHERE lower(username) = lower(?)", (uname,))
        if await cur.fetchone() is not None:
            raise ValueError(f"用户名 '{uname}' 已存在")

        uid = f"usr-{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        await conn.execute(
            """
            INSERT INTO users (id, username, display_name, password_hash, role, is_active, must_change_password, last_login_at, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, '', ?)
            """,
            (
                uid,
                uname,
                display_name.strip() or uname,
                hash_password(password),
                role,
                int(must_change_password),
                now,
            ),
        )
        await conn.commit()
        cur2 = await conn.execute("SELECT * FROM users WHERE id = ?", (uid,))
        return _public_user(await cur2.fetchone())

    async def _count_other_active_admins(self, exclude_user_id: str) -> int:
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
            (exclude_user_id,),
        )
        row = await cur.fetchone()
        return int(row["cnt"]) if row else 0

    async def update_user(
        self,
        user_id: str,
        *,
        display_name: Optional[str] = None,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> dict[str, Any]:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        existing = await cur.fetchone()
        if existing is None:
            raise ValueError("用户不存在")

        new_role = role if role is not None else existing["role"]
        if new_role not in ("admin", "member"):
            raise ValueError("角色仅限 admin 或 member")
        new_active = bool(is_active) if is_active is not None else bool(existing["is_active"])
        new_name = (
            display_name.strip()
            if display_name is not None and display_name.strip()
            else existing["display_name"]
        )

        if existing["role"] == "admin" and (new_role != "admin" or not new_active):
            if await self._count_other_active_admins(user_id) == 0:
                raise ValueError("系统至少保留一名启用状态的管理员账号")

        await conn.execute(
            "UPDATE users SET display_name = ?, role = ?, is_active = ? WHERE id = ?",
            (new_name, new_role, int(new_active), user_id),
        )
        if not new_active:
            await conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))
        await conn.commit()
        cur2 = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        return _public_user(await cur2.fetchone())

    async def reset_user_password(
        self,
        user_id: str,
        new_password: str,
        *,
        must_change_password: bool = True,
    ) -> dict[str, Any]:
        if len(new_password) < 6:
            raise ValueError("重置密码长度至少为 6 位")
        conn = self._require_conn()
        cur = await conn.execute("SELECT id FROM users WHERE id = ?", (user_id,))
        if await cur.fetchone() is None:
            raise ValueError("用户不存在")
        await conn.execute(
            "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
            (hash_password(new_password), int(must_change_password), user_id),
        )
        await conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))
        await conn.commit()
        cur2 = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        return _public_user(await cur2.fetchone())

    async def delete_user(self, user_id: str) -> bool:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        existing = await cur.fetchone()
        if existing is None:
            return False
        if existing["role"] == "admin" and await self._count_other_active_admins(user_id) == 0:
            raise ValueError("不能删除系统最后一名管理员账号")

        await conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))
        del_cur = await conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        await conn.commit()
        return del_cur.rowcount > 0
