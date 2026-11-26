"""Async SQLite persistence with multi-user auth, forced password change, and user-isolated data."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path
import secrets
from typing import Any, Optional
import uuid

import aiosqlite

STALE_PROFILE_DAYS = 30
TOKEN_TTL_DAYS = 30

INITIAL_FAMILY_USERS: list[tuple[str, str, str, str]] = [
    # (username, display_name, role, initial_password)
    ("willis", "爸爸", "admin", "123456"),
    ("nami", "妈妈", "member", "123456"),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_stale(updated_at: Optional[str]) -> bool:
    if not updated_at:
        return False
    try:
        dt = datetime.fromisoformat(updated_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - dt > timedelta(days=STALE_PROFILE_DAYS)
    except ValueError:
        return False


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
        **({"session_count": int(d["session_count"])} if "session_count" in d else {}),
    }


class AgentStorage:
    """SQLite repository backing users, auth tokens, and user-isolated sessions/messages/profiles."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def initialize(self) -> None:
        """Open connection, create/migrate tables, and seed initial family accounts."""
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

            CREATE TABLE IF NOT EXISTS baby_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '我家宝宝',
                age_stage TEXT NOT NULL DEFAULT '',
                birth_date TEXT NOT NULL DEFAULT '',
                weight_kg TEXT NOT NULL DEFAULT '',
                allergies TEXT NOT NULL DEFAULT '',
                feeding_mode TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '新对话',
                pinned INTEGER NOT NULL DEFAULT 0,
                collection_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                thinking TEXT NOT NULL DEFAULT '',
                citations_json TEXT NOT NULL DEFAULT '[]',
                trace_json TEXT NOT NULL DEFAULT '[]',
                safety_alerts_json TEXT NOT NULL DEFAULT '[]',
                feedback TEXT DEFAULT NULL,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_chat_messages_session
            ON chat_messages(session_id, created_at);
            """
        )

        # Smooth schema migration for existing chat_sessions table without user_id
        cur = await self._conn.execute("PRAGMA table_info(chat_sessions)")
        cols = {row["name"] for row in await cur.fetchall()}
        if "user_id" not in cols:
            await self._conn.execute(
                "ALTER TABLE chat_sessions ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
            )

        await self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user ON chat_sessions(user_id, updated_at)"
        )

        # Seed initial family accounts if users table is empty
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
            raise RuntimeError("AgentStorage is not initialized")
        return self._conn

    # ---------- Users & Authentication ----------

    async def authenticate(self, username: str, password: str) -> Optional[tuple[dict[str, Any], str]]:
        """Verify credentials, issue a 30-day token, and return (user_dict, token)."""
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
        updated_row = await cur2.fetchone()
        return _public_user(updated_row), token

    async def get_user_by_token(self, token: str) -> Optional[dict[str, Any]]:
        """Resolve an active, non-expired token to its user dict."""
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
        """Verify old password, enforce new password policy, and clear must_change_password."""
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
            SELECT u.*,
                   (SELECT COUNT(*) FROM chat_sessions s WHERE s.user_id = u.id) AS session_count
            FROM users u
            ORDER BY CASE WHEN u.role = 'admin' THEN 0 ELSE 1 END, u.created_at ASC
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
        cur2 = await conn.execute("SELECT *, 0 AS session_count FROM users WHERE id = ?", (uid,))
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
        new_name = display_name.strip() if display_name is not None and display_name.strip() else existing["display_name"]

        # Protect the last active admin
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
        cur2 = await conn.execute(
            """
            SELECT u.*, (SELECT COUNT(*) FROM chat_sessions s WHERE s.user_id = u.id) AS session_count
            FROM users u WHERE u.id = ?
            """,
            (user_id,),
        )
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
        cur2 = await conn.execute(
            """
            SELECT u.*, (SELECT COUNT(*) FROM chat_sessions s WHERE s.user_id = u.id) AS session_count
            FROM users u WHERE u.id = ?
            """,
            (user_id,),
        )
        return _public_user(await cur2.fetchone())

    async def delete_user(self, user_id: str) -> bool:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        existing = await cur.fetchone()
        if existing is None:
            return False
        if existing["role"] == "admin" and await self._count_other_active_admins(user_id) == 0:
            raise ValueError("不能删除系统最后一名管理员账号")

        await conn.execute("DELETE FROM chat_sessions WHERE user_id = ?", (user_id,))
        await conn.execute("DELETE FROM baby_profiles WHERE id = ?", (user_id,))
        await conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))
        del_cur = await conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        await conn.commit()
        return del_cur.rowcount > 0

    # ---------- User-Isolated Baby Profile ----------

    async def get_profile(self, user_id: str) -> dict[str, Any]:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM baby_profiles WHERE id = ?", (user_id,))
        row = await cur.fetchone()
        if row is None:
            return {
                "id": user_id,
                "name": "我家宝宝",
                "age_stage": "",
                "birth_date": "",
                "weight_kg": "",
                "allergies": "",
                "feeding_mode": "",
                "notes": "",
                "updated_at": _now_iso(),
                "is_stale": False,
            }
        data = dict(row)
        data["is_stale"] = bool(data.get("age_stage") or data.get("weight_kg")) and _is_stale(
            data.get("updated_at")
        )
        return data

    async def update_profile(
        self,
        *,
        user_id: str,
        name: str = "我家宝宝",
        age_stage: str = "",
        birth_date: str = "",
        weight_kg: str = "",
        allergies: str = "",
        feeding_mode: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        conn = self._require_conn()
        now = _now_iso()
        await conn.execute(
            """
            INSERT INTO baby_profiles
                (id, name, age_stage, birth_date, weight_kg, allergies, feeding_mode, notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                age_stage = excluded.age_stage,
                birth_date = excluded.birth_date,
                weight_kg = excluded.weight_kg,
                allergies = excluded.allergies,
                feeding_mode = excluded.feeding_mode,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                name.strip() or "我家宝宝",
                age_stage.strip(),
                birth_date.strip(),
                weight_kg.strip(),
                allergies.strip(),
                feeding_mode.strip(),
                notes.strip(),
                now,
            ),
        )
        await conn.commit()
        return await self.get_profile(user_id)

    # ---------- User-Isolated Chat Sessions ----------

    async def create_session(
        self,
        *,
        user_id: str,
        session_id: Optional[str] = None,
        title: str = "新对话",
        collection_name: str = "",
    ) -> dict[str, Any]:
        conn = self._require_conn()
        sid = session_id or f"sess-{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        await conn.execute(
            """
            INSERT OR IGNORE INTO chat_sessions (id, user_id, title, pinned, collection_name, created_at, updated_at)
            VALUES (?, ?, ?, 0, ?, ?, ?)
            """,
            (sid, user_id, title.strip() or "新对话", collection_name.strip(), now, now),
        )
        await conn.commit()
        return await self.get_session(sid, user_id=user_id)  # type: ignore[return-value]

    async def get_session(self, session_id: str, *, user_id: str) -> Optional[dict[str, Any]]:
        if not user_id:
            return None
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT * FROM chat_sessions WHERE id = ? AND user_id = ? AND user_id != ''",
            (session_id, user_id),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        d = dict(row)
        d["pinned"] = bool(d["pinned"])
        return d

    async def list_sessions(self, *, user_id: str, q: str = "", limit: int = 100) -> list[dict[str, Any]]:
        if not user_id:
            return []
        conn = self._require_conn()
        if q.strip():
            like = f"%{q.strip()}%"
            cur = await conn.execute(
                """
                SELECT s.*,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count
                FROM chat_sessions s
                WHERE s.user_id = ? AND s.user_id != ''
                  AND (
                      s.title LIKE ?
                      OR EXISTS (
                          SELECT 1 FROM chat_messages m
                          WHERE m.session_id = s.id AND m.content LIKE ?
                      )
                  )
                ORDER BY s.pinned DESC, s.updated_at DESC
                LIMIT ?
                """,
                (user_id, like, like, limit),
            )
        else:
            cur = await conn.execute(
                """
                SELECT s.*,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count
                FROM chat_sessions s
                WHERE s.user_id = ? AND s.user_id != ''
                ORDER BY s.pinned DESC, s.updated_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            )
        rows = await cur.fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["pinned"] = bool(d["pinned"])
            result.append(d)
        return result

    async def update_session(
        self,
        session_id: str,
        *,
        user_id: str,
        title: Optional[str] = None,
        pinned: Optional[bool] = None,
        collection_name: Optional[str] = None,
        touch: bool = True,
    ) -> Optional[dict[str, Any]]:
        conn = self._require_conn()
        existing = await self.get_session(session_id, user_id=user_id)
        if existing is None:
            return None

        new_title = title.strip() if title is not None and title.strip() else existing["title"]
        new_pinned = int(pinned) if pinned is not None else int(existing["pinned"])
        new_col = (
            collection_name.strip()
            if collection_name is not None
            else existing["collection_name"]
        )
        new_updated = _now_iso() if touch else existing["updated_at"]
        await conn.execute(
            """
            UPDATE chat_sessions
            SET title = ?, pinned = ?, collection_name = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (new_title, new_pinned, new_col, new_updated, session_id, user_id),
        )
        await conn.commit()
        return await self.get_session(session_id, user_id=user_id)

    async def delete_session(self, session_id: str, *, user_id: str) -> bool:
        conn = self._require_conn()
        cur = await conn.execute(
            "DELETE FROM chat_sessions WHERE id = ? AND user_id = ?",
            (session_id, user_id),
        )
        await conn.commit()
        return cur.rowcount > 0

    # ---------- Chat Messages ----------

    async def add_message(
        self,
        *,
        session_id: str,
        role: str,
        content: str,
        thinking: str = "",
        citations: Optional[list[dict[str, Any]]] = None,
        trace: Optional[list[dict[str, Any]]] = None,
        safety_alerts: Optional[list[dict[str, Any]]] = None,
        latency_ms: int = 0,
        message_id: Optional[str] = None,
    ) -> dict[str, Any]:
        conn = self._require_conn()
        mid = message_id or f"msg-{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        await conn.execute(
            """
            INSERT INTO chat_messages (
                id, session_id, role, content, thinking,
                citations_json, trace_json, safety_alerts_json,
                feedback, latency_ms, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                mid,
                session_id,
                role,
                content,
                thinking,
                json.dumps(citations or [], ensure_ascii=False),
                json.dumps(trace or [], ensure_ascii=False),
                json.dumps(safety_alerts or [], ensure_ascii=False),
                latency_ms,
                now,
            ),
        )
        await conn.execute(
            "UPDATE chat_sessions SET updated_at = ? WHERE id = ?",
            (now, session_id),
        )
        await conn.commit()
        return {
            "id": mid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "thinking": thinking,
            "citations": citations or [],
            "trace": trace or [],
            "safety_alerts": safety_alerts or [],
            "feedback": None,
            "latency_ms": latency_ms,
            "created_at": now,
        }

    async def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        conn = self._require_conn()
        cur = await conn.execute(
            """
            SELECT * FROM chat_messages
            WHERE session_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (session_id,),
        )
        rows = await cur.fetchall()
        msgs: list[dict[str, Any]] = []
        for r in rows:
            msgs.append(
                {
                    "id": r["id"],
                    "session_id": r["session_id"],
                    "role": r["role"],
                    "content": r["content"],
                    "thinking": r["thinking"],
                    "citations": json.loads(r["citations_json"] or "[]"),
                    "trace": json.loads(r["trace_json"] or "[]"),
                    "safety_alerts": json.loads(r["safety_alerts_json"] or "[]"),
                    "feedback": r["feedback"],
                    "latency_ms": r["latency_ms"],
                    "created_at": r["created_at"],
                }
            )
        return msgs

    async def truncate_messages_from(self, session_id: str, message_id: str) -> int:
        """Delete a message and all subsequent messages in a session."""
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT rowid FROM chat_messages WHERE id = ? AND session_id = ?",
            (message_id, session_id),
        )
        row = await cur.fetchone()
        if row is None:
            return 0
        del_cur = await conn.execute(
            "DELETE FROM chat_messages WHERE session_id = ? AND rowid >= ?",
            (session_id, row["rowid"]),
        )
        await conn.commit()
        return del_cur.rowcount

    async def set_message_feedback(
        self,
        message_id: str,
        feedback: Optional[str],
        *,
        user_id: str,
    ) -> bool:
        conn = self._require_conn()
        cur = await conn.execute(
            """
            UPDATE chat_messages
            SET feedback = ?
            WHERE id = ?
              AND session_id IN (SELECT id FROM chat_sessions WHERE user_id = ?)
            """,
            (feedback, message_id, user_id),
        )
        await conn.commit()
        return cur.rowcount > 0
