"""FastAPI application serving online search, MCP SSE, and /admin web management console."""

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import shutil
from typing import Any, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
import httpx

from kb_common.config import get_settings
from kb_common.models import (
    AdminOverview,
    AliasSwitchRequest,
    DocumentSummary,
    IngestTriggerRequest,
    ReindexRequest,
    SearchRequest,
    SearchResponse,
    SystemTelemetry,
    TaskInfo,
)
from kb_common.qdrant_admin import QdrantAliasManager
from kb_common.tasks import TaskManager
from kb_common.telemetry import TelemetrySampler
from kb_ingest.engine import IngestEngine
from kb_ingest.parser import SUPPORTED_EXTENSIONS
from kb_server.inference import InfinityClient
from kb_server.mcp_app import create_mcp_server
from kb_server.retrieval import HybridRetrieverService

logger = logging.getLogger("kb_server")

settings = get_settings()
alias_manager = QdrantAliasManager(
    url=settings.qdrant_url,
    alias_name=settings.qdrant_alias,
    embedding_dim=settings.embedding_dim,
)
infinity_client = InfinityClient(
    base_url=settings.infinity_url,
    embedding_model=settings.embedding_model,
    reranker_model=settings.reranker_model,
    query_instruction=settings.query_instruction,
    timeout=settings.request_timeout,
)
retriever = HybridRetrieverService(
    qdrant_client=alias_manager.client,
    infinity=infinity_client,
    settings=settings,
)
ingest_engine = IngestEngine(settings=settings, alias_manager=alias_manager)
task_manager = TaskManager()
telemetry_sampler = TelemetrySampler(max_points=30)
mcp_server = create_mcp_server(retriever=retriever, alias_manager=alias_manager)

STATIC_DIR = Path(__file__).resolve().parent / "static"
AGENT_URL = os.getenv("AGENT_URL", "http://kb-agent:8090").rstrip("/")
ADMIN_COOKIE_NAME = "kb_admin_token"


def _extract_admin_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return (
        request.cookies.get(ADMIN_COOKIE_NAME, "").strip()
        or request.cookies.get("kb_auth_token", "").strip()
    )


async def _fetch_agent_me(token: str) -> Optional[dict[str, Any]]:
    if not token:
        return None
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(
                f"{AGENT_URL}/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            if r.status_code == 200:
                return r.json().get("user")
    except Exception as exc:
        logger.warning("Failed to verify admin token against kb-agent: %s", exc)
    return None


async def require_admin(request: Request) -> dict[str, Any]:
    """Protect /api/v1/admin/* endpoints: require valid admin user with password already changed."""
    token = _extract_admin_token(request)
    user = await _fetch_agent_me(token)
    if user is None:
        raise HTTPException(status_code=401, detail="请先使用管理员账号登录")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅管理员账号可访问管理后台")
    if user.get("must_change_password"):
        raise HTTPException(status_code=403, detail="PASSWORD_CHANGE_REQUIRED")
    return user


async def _proxy_agent_request(
    request: Request,
    method: str,
    path: str,
    body: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    token = _extract_admin_token(request)
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.request(method, f"{AGENT_URL}{path}", headers=headers, json=body)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"账号服务暂不可用: {exc}") from exc
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            detail = r.text
        raise HTTPException(status_code=r.status_code, detail=detail)
    return r.json()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Ensure Qdrant alias exists on startup and close clients on shutdown."""
    try:
        active = alias_manager.ensure_alias_initialized(settings.qdrant_initial_collection)
        logger.info("Qdrant alias '%s' -> '%s' ready.", settings.qdrant_alias, active)
    except Exception as exc:
        logger.warning("Qdrant alias initialization deferred (%s).", exc)
    telemetry_sampler.start(interval_seconds=2.0)
    yield
    await telemetry_sampler.stop()
    await infinity_client.close()
    alias_manager.close()


app = FastAPI(title="Parenting Knowledge Base Server", version="0.2.0", lifespan=lifespan)
app.mount("/mcp", mcp_server.sse_app())


@app.get("/health")
async def health() -> dict[str, object]:
    """Check health of Qdrant, Infinity, and active alias."""
    qdrant_ok = alias_manager.health_check()
    infinity_ok = await infinity_client.health_check()
    active_col = alias_manager.get_active_collection() if qdrant_ok else None
    return {
        "status": "ok" if (qdrant_ok and infinity_ok) else "degraded",
        "qdrant": qdrant_ok,
        "infinity": infinity_ok,
        "active_alias": settings.qdrant_alias,
        "active_collection": active_col,
        "embedding_model": settings.embedding_model,
        "reranker_model": settings.reranker_model,
    }


@app.get("/admin", include_in_schema=False)
async def admin_page() -> FileResponse:
    """Serve the /admin single-page management console."""
    html_path = STATIC_DIR / "admin.html"
    if not html_path.is_file():
        raise HTTPException(status_code=404, detail="Admin UI not found")
    return FileResponse(html_path)


@app.post("/api/v1/search", response_model=SearchResponse)
async def api_search(req: SearchRequest) -> SearchResponse:
    """Execute hybrid Dense+Sparse search with parent-child merge and reranking."""
    return await retriever.search(req)


@app.get("/api/v1/documents", response_model=list[DocumentSummary])
async def api_list_documents() -> list[DocumentSummary]:
    """List all indexed documents in the active collection."""
    return alias_manager.list_documents()


@app.get("/api/v1/collections/public")
async def api_public_collections() -> dict[str, Any]:
    """Return available aliases and collection names for /chat selector."""
    qdrant_ok = alias_manager.health_check()
    raw_aliases = alias_manager.list_all_aliases() if qdrant_ok else {}
    aliases = [{"alias_name": k, "collection_name": v} for k, v in raw_aliases.items()]
    collections = [c.model_dump() for c in alias_manager.list_collections()] if qdrant_ok else []
    return {
        "active_alias": settings.qdrant_alias,
        "aliases": aliases,
        "collections": collections,
    }


@app.post("/api/v1/admin/auth/login")
async def api_admin_login(body: dict[str, Any], response: Response) -> dict[str, Any]:
    """Authenticate an admin user against kb-agent and set HttpOnly cookie."""
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(f"{AGENT_URL}/api/v1/auth/login", json=body)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"认证服务暂不可用: {exc}") from exc
    if r.status_code >= 400:
        detail = r.json().get("detail", "登录失败") if r.headers.get("content-type", "").startswith("application/json") else r.text
        raise HTTPException(status_code=r.status_code, detail=detail)

    data = r.json()
    user = data.get("user") or {}
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅管理员账号可登录管理后台")
    token = data.get("token", "")
    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=token,
        max_age=30 * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return data


@app.post("/api/v1/admin/auth/logout")
async def api_admin_logout(request: Request, response: Response) -> dict[str, Any]:
    token = _extract_admin_token(request)
    if token:
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                await client.post(
                    f"{AGENT_URL}/api/v1/auth/logout",
                    headers={"Authorization": f"Bearer {token}"},
                )
        except Exception:
            pass
    response.delete_cookie(key=ADMIN_COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/v1/admin/auth/me")
async def api_admin_me(request: Request) -> dict[str, Any]:
    token = _extract_admin_token(request)
    user = await _fetch_agent_me(token)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅管理员账号可访问管理后台")
    return {"user": user}


@app.post("/api/v1/admin/auth/change-password")
async def api_admin_change_password(body: dict[str, Any], request: Request) -> dict[str, Any]:
    return await _proxy_agent_request(request, "POST", "/api/v1/auth/change-password", body)


@app.get("/api/v1/admin/users")
async def api_admin_list_users(
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    return await _proxy_agent_request(request, "GET", "/api/v1/users")


@app.post("/api/v1/admin/users")
async def api_admin_create_user(
    body: dict[str, Any],
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    return await _proxy_agent_request(request, "POST", "/api/v1/users", body)


@app.patch("/api/v1/admin/users/{user_id}")
async def api_admin_update_user(
    user_id: str,
    body: dict[str, Any],
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    return await _proxy_agent_request(request, "PATCH", f"/api/v1/users/{user_id}", body)


@app.post("/api/v1/admin/users/{user_id}/reset-password")
async def api_admin_reset_user_password(
    user_id: str,
    body: dict[str, Any],
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    return await _proxy_agent_request(
        request, "POST", f"/api/v1/users/{user_id}/reset-password", body
    )


@app.delete("/api/v1/admin/users/{user_id}")
async def api_admin_delete_user(
    user_id: str,
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    return await _proxy_agent_request(request, "DELETE", f"/api/v1/users/{user_id}")


@app.get("/api/v1/admin/overview", response_model=AdminOverview)
async def api_admin_overview(_admin: dict[str, Any] = Depends(require_admin)) -> AdminOverview:
    """Return full system overview for the admin dashboard."""
    qdrant_ok = alias_manager.health_check()
    infinity_ok = await infinity_client.health_check()
    aliases = alias_manager.list_all_aliases() if qdrant_ok else {}
    active_col = aliases.get(settings.qdrant_alias)
    docs, cat_stats = alias_manager.list_documents_and_categories() if qdrant_ok else ([], {})
    collections = alias_manager.list_collections() if qdrant_ok else []
    return AdminOverview(
        qdrant_healthy=qdrant_ok,
        infinity_healthy=infinity_ok,
        active_alias=settings.qdrant_alias,
        active_collection=active_col,
        aliases=aliases,
        embedding_model=settings.embedding_model,
        reranker_model=settings.reranker_model,
        total_documents=len(docs),
        total_chunks=sum(d.chunk_count for d in docs),
        category_stats=cat_stats,
        collections=collections,
    )


@app.get("/api/v1/admin/telemetry", response_model=SystemTelemetry)
async def api_admin_telemetry(_admin: dict[str, Any] = Depends(require_admin)) -> SystemTelemetry:
    """Return latest CPU, RAM, and GPU telemetry with 60s history."""
    return telemetry_sampler.get_latest()


@app.delete("/api/v1/admin/collections/{collection_name}")
async def api_admin_delete_collection(
    collection_name: str,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, str]:
    """Delete an inactive physical collection."""
    try:
        alias_manager.delete_collection(collection_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "deleted", "collection": collection_name}


@app.post("/api/v1/admin/upload", response_model=TaskInfo)
async def api_admin_upload(
    file: UploadFile = File(...),
    source_name: Optional[str] = Form(default=None),
    auto_ingest: bool = Form(default=True),
    _admin: dict[str, Any] = Depends(require_admin),
) -> TaskInfo:
    """Save uploaded PDF/document to raw_docs and optionally trigger async ingestion."""
    filename = Path(file.filename or "uploaded_doc").name
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"不支持的文件格式: {suffix}")

    settings.raw_docs_dir.mkdir(parents=True, exist_ok=True)
    dest = settings.raw_docs_dir / filename
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    if not auto_ingest:
        async def _noop(_tid: str) -> None:
            task_manager.update_task(_tid, message=f"已保存文件 {filename}（未触发入库）")

        return task_manager.submit("upload", None, _noop)

    async def _run_ingest(task_id: str) -> None:
        task_manager.update_task(task_id, progress=20, message=f"正在解析并向量化: {filename}")
        res = await asyncio.to_thread(
            ingest_engine.ingest_single_file,
            dest,
            None,
            source_name,
            False,
        )
        task_manager.update_task(
            task_id,
            processed_files=1,
            total_files=1,
            inserted_chunks=int(res["inserted"]),
            skipped_chunks=int(res["skipped"]),
            message=f"完成 {filename}: 新增 {res['inserted']} 条，跳过 {res['skipped']} 条",
        )

    return task_manager.submit("ingest", alias_manager.get_active_collection(), _run_ingest)


@app.post("/api/v1/admin/ingest", response_model=TaskInfo)
async def api_admin_ingest(
    req: IngestTriggerRequest,
    _admin: dict[str, Any] = Depends(require_admin),
) -> TaskInfo:
    """Trigger incremental scan/ingestion of raw_docs in a non-blocking background worker."""
    async def _run(task_id: str) -> None:
        if req.file_name:
            target = settings.raw_docs_dir / Path(req.file_name).name
            if not target.is_file():
                raise FileNotFoundError(f"文件不存在: {target}")
            task_manager.update_task(task_id, total_files=1, message=f"正在刷入: {target.name}")
            res = await asyncio.to_thread(
                ingest_engine.ingest_single_file, target, None, req.source_name, False
            )
            task_manager.update_task(
                task_id,
                processed_files=1,
                inserted_chunks=int(res["inserted"]),
                skipped_chunks=int(res["skipped"]),
                message=f"完成 {target.name}: 新增 {res['inserted']}，跳过 {res['skipped']}",
            )
            return

        def _on_progress(done: int, total: int, ins: int, skip: int, fname: str) -> None:
            pct = int(10 + 85 * (done / max(total, 1)))
            task_manager.update_task(
                task_id,
                progress=pct,
                processed_files=done,
                total_files=total,
                inserted_chunks=ins,
                skipped_chunks=skip,
                message=f"已处理 ({done}/{total}): {fname}",
            )

        summary = await asyncio.to_thread(
            ingest_engine.ingest_directory, None, None, False, _on_progress
        )
        task_manager.update_task(
            task_id,
            processed_files=summary["processed_files"],
            total_files=summary["processed_files"],
            inserted_chunks=summary["inserted_chunks"],
            skipped_chunks=summary["skipped_chunks"],
            message=f"目录扫描完成: 共 {summary['processed_files']} 份文档，新增 {summary['inserted_chunks']} 条",
        )

    return task_manager.submit("ingest", alias_manager.get_active_collection(), _run)


@app.post("/api/v1/admin/replace/{doc_id}", response_model=TaskInfo)
async def api_admin_replace(
    doc_id: str,
    _admin: dict[str, Any] = Depends(require_admin),
) -> TaskInfo:
    """Delete old chunks for doc_id and re-ingest the matching file from raw_docs."""
    docs = {d.doc_id: d for d in alias_manager.list_documents()}
    doc = docs.get(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="未找到该文档记录")

    target = settings.raw_docs_dir / doc.file_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"原始文件不存在: {target}")

    async def _run(task_id: str) -> None:
        task_manager.update_task(task_id, total_files=1, progress=20, message=f"正在重新刷入: {doc.file_name}")
        res = await asyncio.to_thread(
            ingest_engine.ingest_single_file, target, None, doc.source, True
        )
        task_manager.update_task(
            task_id,
            processed_files=1,
            inserted_chunks=int(res["inserted"]),
            message=f"重新刷入完成: {doc.file_name} ({res['inserted']} 条)",
        )

    return task_manager.submit("replace", alias_manager.get_active_collection(), _run)


@app.delete("/api/v1/admin/documents/{doc_id}")
async def api_admin_delete_document(
    doc_id: str,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, str]:
    """Delete all vectors belonging to doc_id from the active collection."""
    active = alias_manager.get_active_collection()
    if not active:
        raise HTTPException(status_code=404, detail="无活跃 Collection")
    alias_manager.delete_document(active, doc_id)
    return {"status": "deleted", "doc_id": doc_id}


@app.post("/api/v1/admin/reindex", response_model=TaskInfo)
async def api_admin_reindex(
    req: ReindexRequest,
    _admin: dict[str, Any] = Depends(require_admin),
) -> TaskInfo:
    """Trigger full reindex of all raw_docs into a new versioned collection."""
    async def _run(task_id: str) -> None:
        def _on_progress(done: int, total: int, ins: int, skip: int, fname: str) -> None:
            pct = int(10 + 85 * (done / max(total, 1)))
            task_manager.update_task(
                task_id,
                progress=pct,
                processed_files=done,
                total_files=total,
                inserted_chunks=ins,
                skipped_chunks=skip,
                message=f"重刷 ({done}/{total}): {fname}",
            )

        summary = await asyncio.to_thread(
            ingest_engine.reindex_all,
            req.target_collection,
            req.auto_switch_alias,
            _on_progress,
        )
        task_manager.update_task(
            task_id,
            processed_files=int(summary["processed_files"]),
            total_files=int(summary["processed_files"]),
            inserted_chunks=int(summary["inserted_chunks"]),
            message=f"全量重刷完成 -> {req.target_collection} (别名切换: {req.auto_switch_alias})",
        )

    return task_manager.submit("reindex", req.target_collection, _run)


@app.post("/api/v1/admin/alias/switch")
async def api_admin_switch_alias(
    req: AliasSwitchRequest,
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, object]:
    """Atomically switch the active alias to target_collection."""
    old_col = alias_manager.get_active_collection()
    try:
        alias_manager.switch_alias(req.target_collection)
        if req.delete_old and old_col and old_col != req.target_collection:
            alias_manager.delete_collection(old_col)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "switched",
        "alias": settings.qdrant_alias,
        "previous_collection": old_col,
        "active_collection": req.target_collection,
    }


@app.get("/api/v1/admin/tasks", response_model=list[TaskInfo])
async def api_admin_tasks(_admin: dict[str, Any] = Depends(require_admin)) -> list[TaskInfo]:
    """List background ingestion and reindex tasks."""
    return task_manager.list_tasks()
