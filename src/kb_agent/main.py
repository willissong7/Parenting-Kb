"""FastAPI server for the LangGraph Parenting Agent (/chat).

Owns conversation & baby profile persistence (agent_chat.db) and delegates IAM
authentication unidirectionally to kb-server (auth.db).
"""

import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import time
from typing import Any, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
import httpx
from pydantic import BaseModel, Field

from kb_agent.config import get_agent_settings
from kb_agent.graph import stream_agent_events
from kb_agent.storage import AgentStorage

logger = logging.getLogger("kb_agent")
settings = get_agent_settings()
STATIC_DIR = Path(__file__).resolve().parent / "static"
AUTH_COOKIE_NAME = "kb_auth_token"

_storage: Optional[AgentStorage] = None


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6)


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1)
    session_id: Optional[str] = Field(default=None)
    thread_id: Optional[str] = Field(default=None)
    baby_age: Optional[str] = Field(default=None)
    collection_name: Optional[str] = Field(default=None)
    fast_mode: bool = Field(default=True)
    truncate_from_message_id: Optional[str] = Field(default=None)


class CreateSessionRequest(BaseModel):
    title: str = Field(default="新对话")
    collection_name: str = Field(default="")


class UpdateSessionRequest(BaseModel):
    title: Optional[str] = None
    pinned: Optional[bool] = None
    collection_name: Optional[str] = None


class BabyProfileRequest(BaseModel):
    name: str = Field(default="我家宝宝")
    age_stage: str = Field(default="")
    birth_date: str = Field(default="")
    weight_kg: str = Field(default="")
    allergies: str = Field(default="")
    feeding_mode: str = Field(default="")
    notes: str = Field(default="")


class FeedbackRequest(BaseModel):
    feedback: Optional[Literal["up", "down"]] = None


def _kb_server_root() -> str:
    return settings.mcp_server_url.split("/mcp")[0].rstrip("/")


def _derive_session_title(query: str) -> str:
    cleaned = " ".join((query or "").strip().split())
    if len(cleaned) <= 22:
        return cleaned or "新对话"
    return cleaned[:22] + "…"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize SQLite storage for sessions, messages, and baby profiles."""
    global _storage
    _storage = AgentStorage(settings.agent_db_path)
    await _storage.initialize()
    logger.info("Agent SQLite storage ready at %s", settings.agent_db_path)
    yield
    if _storage:
        await _storage.close()
        _storage = None


app = FastAPI(title="Parenting KB LangGraph Agent", version="0.5.0", lifespan=lifespan)


def _require_storage() -> AgentStorage:
    if _storage is None:
        raise HTTPException(status_code=503, detail="Storage not initialized")
    return _storage


def _extract_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(AUTH_COOKIE_NAME, "").strip()


async def _call_kb_auth(
    method: str,
    path: str,
    *,
    token: str = "",
    body: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.request(
                method, f"{_kb_server_root()}{path}", headers=headers, json=body
            )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"认证服务不可用: {exc}") from exc
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            detail = r.text
        raise HTTPException(status_code=r.status_code, detail=detail)
    return r.json()


async def _get_authenticated_user(request: Request) -> dict[str, Any]:
    token = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="请先登录")
    data = await _call_kb_auth("GET", "/api/v1/auth/me", token=token)
    user = data.get("user")
    if not user:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return user


async def require_active_user(user: dict[str, Any] = Depends(_get_authenticated_user)) -> dict[str, Any]:
    if user.get("must_change_password"):
        raise HTTPException(status_code=403, detail="PASSWORD_CHANGE_REQUIRED")
    return user


# ---------- Public Pages & Health ----------


@app.get("/", include_in_schema=False)
async def chat_page() -> FileResponse:
    """Serve the modern light-theme /chat web interface."""
    html = STATIC_DIR / "chat.html"
    if not html.is_file():
        raise HTTPException(status_code=404, detail="Chat UI not found")
    return FileResponse(html)


@app.get("/health")
async def health() -> dict[str, object]:
    """Check connectivity to llama.cpp llm-server and kb-server."""
    llm_ok = False
    kb_ok = False
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            llm_root = settings.llm_base_url.removesuffix("/v1")
            r = await client.get(f"{llm_root}/health")
            llm_ok = r.status_code == 200
        except Exception:
            pass
        try:
            r = await client.get(f"{_kb_server_root()}/health")
            kb_ok = r.status_code == 200
        except Exception:
            pass

    return {
        "status": "ok" if (llm_ok and kb_ok) else "degraded",
        "llm_server": llm_ok,
        "kb_server": kb_ok,
        "model": settings.llm_model_name,
    }


# ---------- Auth Proxy Endpoints (Unidirectional -> kb-server auth.db) ----------


@app.post("/api/v1/auth/login")
async def auth_login(req: LoginRequest, response: Response) -> dict[str, Any]:
    data = await _call_kb_auth(
        "POST", "/api/v1/auth/login", body={"username": req.username, "password": req.password}
    )
    token = data.get("token", "")
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=30 * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return data


@app.post("/api/v1/auth/logout")
async def auth_logout(request: Request, response: Response) -> dict[str, Any]:
    token = _extract_token(request)
    if token:
        try:
            await _call_kb_auth("POST", "/api/v1/auth/logout", token=token)
        except Exception:
            pass
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/v1/auth/me")
async def auth_me(user: dict[str, Any] = Depends(_get_authenticated_user)) -> dict[str, Any]:
    return {"user": user}


@app.post("/api/v1/auth/change-password")
async def auth_change_password(
    req: ChangePasswordRequest,
    request: Request,
) -> dict[str, Any]:
    token = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="请先登录")
    return await _call_kb_auth(
        "POST",
        "/api/v1/auth/change-password",
        token=token,
        body={"old_password": req.old_password, "new_password": req.new_password},
    )


# ---------- Collections Proxy ----------


@app.get("/api/v1/collections")
async def list_collections(
    _user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            r = await client.get(f"{_kb_server_root()}/api/v1/collections/public")
            if r.status_code == 200:
                return r.json()
    except Exception as exc:
        logger.warning("Failed to fetch collections from kb-server: %s", exc)
    return {"active_alias": "parenting_kb", "aliases": [], "collections": []}


# ---------- User-Isolated Baby Profile API ----------


@app.get("/api/v1/profile")
async def get_baby_profile(user: dict[str, Any] = Depends(require_active_user)) -> dict[str, Any]:
    return await _require_storage().get_profile(user["id"])


@app.put("/api/v1/profile")
async def update_baby_profile(
    req: BabyProfileRequest,
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    return await _require_storage().update_profile(
        user_id=user["id"],
        name=req.name,
        age_stage=req.age_stage,
        birth_date=req.birth_date,
        weight_kg=req.weight_kg,
        allergies=req.allergies,
        feeding_mode=req.feeding_mode,
        notes=req.notes,
    )


# ---------- User-Isolated Sessions & Messages CRUD ----------


@app.get("/api/v1/sessions")
async def list_sessions(
    q: str = Query(default=""),
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    items = await _require_storage().list_sessions(user_id=user["id"], q=q)
    return {"items": items}


@app.post("/api/v1/sessions")
async def create_session(
    req: CreateSessionRequest,
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    return await _require_storage().create_session(
        user_id=user["id"],
        title=req.title,
        collection_name=req.collection_name,
    )


@app.patch("/api/v1/sessions/{session_id}")
async def update_session(
    session_id: str,
    req: UpdateSessionRequest,
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    updated = await _require_storage().update_session(
        session_id,
        user_id=user["id"],
        title=req.title,
        pinned=req.pinned,
        collection_name=req.collection_name,
        touch=False,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return updated


@app.delete("/api/v1/sessions/{session_id}")
async def delete_session(
    session_id: str,
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    deleted = await _require_storage().delete_session(session_id, user_id=user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"deleted": True, "session_id": session_id}


@app.get("/api/v1/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    storage = _require_storage()
    sess = await storage.get_session(session_id, user_id=user["id"])
    if sess is None:
        raise HTTPException(status_code=404, detail="Session not found")
    msgs = await storage.get_messages(session_id)
    return {"session": sess, "items": msgs}


@app.post("/api/v1/messages/{message_id}/feedback")
async def set_feedback(
    message_id: str,
    req: FeedbackRequest,
    user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    ok = await _require_storage().set_message_feedback(
        message_id, req.feedback, user_id=user["id"]
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"ok": True, "message_id": message_id, "feedback": req.feedback}


# ---------- User-Isolated Streaming Chat Endpoint ----------


@app.post("/api/v1/chat/stream")
async def chat_stream(
    req: ChatRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_active_user),
) -> StreamingResponse:
    """Stream 7-node LangGraph events via SSE with strict user isolation."""
    storage = _require_storage()
    sid = req.session_id or req.thread_id or None
    sess = await storage.get_session(sid, user_id=user["id"]) if sid else None
    if sess is None:
        sess = await storage.create_session(
            user_id=user["id"],
            session_id=None,
            title=_derive_session_title(req.query),
            collection_name=req.collection_name or "",
        )
    session_id = sess["id"]

    if req.truncate_from_message_id:
        await storage.truncate_messages_from(session_id, req.truncate_from_message_id)

    prior_msgs = await storage.get_messages(session_id)
    history = [{"role": m["role"], "content": m["content"]} for m in prior_msgs]

    new_title = sess["title"]
    if len(prior_msgs) == 0 and sess["title"] in ("新对话", ""):
        new_title = _derive_session_title(req.query)
        await storage.update_session(session_id, user_id=user["id"], title=new_title)

    user_msg = await storage.add_message(session_id=session_id, role="user", content=req.query)

    profile = await storage.get_profile(user["id"])
    if req.baby_age is not None:
        profile = {**profile, "age_stage": req.baby_age}

    async def _event_gen():
        started = time.perf_counter()
        answer_chunks: list[str] = []
        thinking_chunks: list[str] = []
        citations: list[dict[str, Any]] = []
        trace_steps: list[dict[str, Any]] = []
        safety_alerts: list[dict[str, Any]] = []

        yield f"data: {json.dumps({'type': 'meta', 'session_id': session_id, 'title': new_title, 'user_message_id': user_msg['id']}, ensure_ascii=False)}\n\n"

        try:
            async for evt in stream_agent_events(
                query=req.query,
                history=history,
                baby_profile=profile,
                settings=settings,
                collection_name=req.collection_name or sess.get("collection_name") or None,
                fast_mode=req.fast_mode,
            ):
                if await request.is_disconnected():
                    logger.info("Client disconnected during stream for session %s", session_id)
                    break

                etype = evt.get("type")
                if etype == "token":
                    answer_chunks.append(str(evt.get("content", "")))
                elif etype == "thinking":
                    thinking_chunks.append(str(evt.get("content", "")))
                elif etype == "citations":
                    citations = list(evt.get("items") or [])  # type: ignore[arg-type]
                elif etype == "safety_alert":
                    safety_alerts = list(evt.get("alerts") or [])  # type: ignore[arg-type]
                elif etype == "step":
                    step_item = {
                        "node": evt.get("node", ""),
                        "status": evt.get("status", ""),
                        "label": evt.get("label", ""),
                        "detail": evt.get("detail", ""),
                    }
                    updated_existing = False
                    for i, existing in enumerate(trace_steps):
                        if existing["node"] == step_item["node"] and existing["status"] == "running":
                            trace_steps[i] = step_item
                            updated_existing = True
                            break
                    if not updated_existing:
                        trace_steps.append(step_item)

                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

        except asyncio.CancelledError:
            logger.info("Stream cancelled for session %s", session_id)
        except Exception as exc:
            logger.exception("Agent stream failed")
            err_text = f"处理请求时发生异常：{exc}"
            answer_chunks.append(err_text)
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)}, ensure_ascii=False)}\n\n"
        finally:
            latency_ms = int((time.perf_counter() - started) * 1000)
            final_answer = "".join(answer_chunks).strip()
            final_thinking = "".join(thinking_chunks).strip()
            if final_answer or final_thinking:
                saved = await storage.add_message(
                    session_id=session_id,
                    role="assistant",
                    content=final_answer,
                    thinking=final_thinking,
                    citations=citations,
                    trace=trace_steps,
                    safety_alerts=safety_alerts,
                    latency_ms=latency_ms,
                )
                done_evt = {
                    "type": "done",
                    "session_id": session_id,
                    "message_id": saved["id"],
                    "title": new_title,
                    "latency_ms": latency_ms,
                }
                yield f"data: {json.dumps(done_evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
