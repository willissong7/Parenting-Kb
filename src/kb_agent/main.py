"""FastAPI server for the v4.1 Multi-User LangGraph Parenting Agent (/chat)."""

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


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=32)
    display_name: str = Field(default="")
    password: str = Field(..., min_length=6)
    role: Literal["admin", "member"] = Field(default="member")
    must_change_password: bool = Field(default=True)


class UpdateUserRequest(BaseModel):
    display_name: Optional[str] = None
    role: Optional[Literal["admin", "member"]] = None
    is_active: Optional[bool] = None


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=6)
    must_change_password: bool = Field(default=True)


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


def _derive_session_title(query: str) -> str:
    cleaned = " ".join((query or "").strip().split())
    if len(cleaned) <= 22:
        return cleaned or "新对话"
    return cleaned[:22] + "…"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize SQLite storage for users, tokens, sessions, messages, and profiles."""
    global _storage
    _storage = AgentStorage(settings.agent_db_path)
    await _storage.initialize()
    logger.info("Agent SQLite storage ready at %s", settings.agent_db_path)
    yield
    if _storage:
        await _storage.close()
        _storage = None


app = FastAPI(title="Parenting KB LangGraph Agent", version="0.4.1", lifespan=lifespan)


def _require_storage() -> AgentStorage:
    if _storage is None:
        raise HTTPException(status_code=503, detail="Storage not initialized")
    return _storage


def _extract_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(AUTH_COOKIE_NAME, "").strip()


async def _get_authenticated_user(request: Request) -> dict[str, Any]:
    token = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="请先登录")
    user = await _require_storage().get_user_by_token(token)
    if user is None:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return user


async def require_active_user(user: dict[str, Any] = Depends(_get_authenticated_user)) -> dict[str, Any]:
    if user.get("must_change_password"):
        raise HTTPException(status_code=403, detail="PASSWORD_CHANGE_REQUIRED")
    return user


async def require_admin_user(user: dict[str, Any] = Depends(require_active_user)) -> dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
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
            kb_root = settings.mcp_server_url.split("/mcp")[0]
            r = await client.get(f"{kb_root}/health")
            kb_ok = r.status_code == 200
        except Exception:
            pass

    return {
        "status": "ok" if (llm_ok and kb_ok) else "degraded",
        "llm_server": llm_ok,
        "kb_server": kb_ok,
        "model": settings.llm_model_name,
    }


# ---------- Authentication APIs ----------


@app.post("/api/v1/auth/login")
async def auth_login(req: LoginRequest, response: Response) -> dict[str, Any]:
    res = await _require_storage().authenticate(req.username, req.password)
    if res is None:
        raise HTTPException(status_code=401, detail="用户名或密码错误，或账号已被禁用")
    user, token = res
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=30 * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"token": token, "user": user}


@app.post("/api/v1/auth/logout")
async def auth_logout(request: Request, response: Response) -> dict[str, Any]:
    token = _extract_token(request)
    if token:
        await _require_storage().revoke_token(token)
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/v1/auth/me")
async def auth_me(user: dict[str, Any] = Depends(_get_authenticated_user)) -> dict[str, Any]:
    return {"user": user}


@app.post("/api/v1/auth/change-password")
async def auth_change_password(
    req: ChangePasswordRequest,
    user: dict[str, Any] = Depends(_get_authenticated_user),
) -> dict[str, Any]:
    try:
        updated = await _require_storage().change_password(
            user["id"], req.old_password, req.new_password
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "user": updated}


# ---------- Admin User Management APIs ----------


@app.get("/api/v1/users")
async def list_users(_admin: dict[str, Any] = Depends(require_admin_user)) -> dict[str, Any]:
    return {"items": await _require_storage().list_users()}


@app.post("/api/v1/users")
async def create_user(
    req: CreateUserRequest,
    _admin: dict[str, Any] = Depends(require_admin_user),
) -> dict[str, Any]:
    try:
        return await _require_storage().create_user(
            username=req.username,
            display_name=req.display_name,
            password=req.password,
            role=req.role,
            must_change_password=req.must_change_password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/v1/users/{user_id}")
async def update_user(
    user_id: str,
    req: UpdateUserRequest,
    _admin: dict[str, Any] = Depends(require_admin_user),
) -> dict[str, Any]:
    try:
        return await _require_storage().update_user(
            user_id,
            display_name=req.display_name,
            role=req.role,
            is_active=req.is_active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/users/{user_id}/reset-password")
async def reset_user_password(
    user_id: str,
    req: ResetPasswordRequest,
    _admin: dict[str, Any] = Depends(require_admin_user),
) -> dict[str, Any]:
    try:
        return await _require_storage().reset_user_password(
            user_id,
            req.new_password,
            must_change_password=req.must_change_password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/v1/users/{user_id}")
async def delete_user(
    user_id: str,
    admin: dict[str, Any] = Depends(require_admin_user),
) -> dict[str, Any]:
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前正在登录的管理员账号")
    try:
        ok = await _require_storage().delete_user(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"deleted": True, "user_id": user_id}


# ---------- Collections Proxy ----------


@app.get("/api/v1/collections")
async def list_collections(
    _user: dict[str, Any] = Depends(require_active_user),
) -> dict[str, Any]:
    """Proxy available aliases & collections from kb-server for /chat target selector."""
    kb_root = settings.mcp_server_url.split("/mcp")[0]
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            r = await client.get(f"{kb_root}/api/v1/collections/public")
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
