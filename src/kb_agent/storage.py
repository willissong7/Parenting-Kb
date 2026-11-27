"""Async SQLite persistence for kb-agent Conversation & Baby Profile domain (agent_chat.db).

IAM (users & auth_tokens) is owned exclusively by kb-server (auth.db).
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Optional
import uuid

import aiosqlite

STALE_PROFILE_DAYS = 30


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


class AgentStorage:
    """SQLite repository backing user-isolated chat sessions, messages, and baby profiles."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def initialize(self) -> None:
        """Open connection and create/migrate conversation & profile tables."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.executescript(
            """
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

        cur = await self._conn.execute("PRAGMA table_info(chat_sessions)")
        cols = {row["name"] for row in await cur.fetchall()}
        if "user_id" not in cols:
            await self._conn.execute(
                "ALTER TABLE chat_sessions ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
            )

        await self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user ON chat_sessions(user_id, updated_at)"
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
