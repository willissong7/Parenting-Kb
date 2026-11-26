# Parenting Knowledge Base (本地育儿知识库与智能问诊助手)

基于 **Qdrant** + **LlamaIndex** + **Infinity GPU** + **`llama.cpp` (`Qwen3-8B-Q4_K_M`)** + **LangGraph** + **FastMCP** 构建的全本地化家庭育儿知识库与多用户 AI 问诊系统。全栈采用 **Docker Compose** 一键编排，提供：

- **育儿智能问答台 (`/chat`, `:8090`)**：现代浅色对话体验（支持家庭多账号独立会话与宝宝档案隔离、首次强制改密、7 节点循证 RAG、可点击原文引用溯源、儿科急症安全预警与深度思考切换）
- **知识库与账号管理台 (`/admin`, `:8088/admin`)**：管理员专属控制台（硬件实时遥测、文档拖拽入库、版本化全量重刷与别名切换、混合检索调试台、家庭账号管理）
- **标准 MCP 服务 (`/mcp/sse` & Stdio)**：供 Antigravity (`agy`)、Claude Code、Codex、OpenCode、Pi Agent 等本地智能体直接调用权威育儿知识库

---

## 硬件基线（实测）

- **内存**：32 GB RAM
- **显卡**：NVIDIA 16 GB VRAM（5 容器满载实测约 `12.6 GB / 16 GB`，预留约 3.4 GB 裕量）

---

## 一键部署与日常启停

| 操作 | Windows (Docker Desktop) | Linux / WSL2 |
| :--- | :--- | :--- |
| **首次一键部署**（含模型下载与健康检查） | `scripts\deploy.bat` | `./scripts/deploy.sh` |
| **日常启动** | `scripts\start.bat` | `./scripts/start.sh` |
| **日常停止** | `scripts\stop.bat` | `./scripts/stop.sh` |
| **仅下载离线模型** | `python scripts\download_models.py` | `python3 scripts/download_models.py` |
| **生成干净源码发布包** | `powershell -ExecutionPolicy Bypass -File scripts\package_release.ps1` | — |

---

## 服务入口与初始账号

| 服务 | 访问地址 | 说明 |
| :--- | :--- | :--- |
| 育儿问答台 (`/chat`) | `http://localhost:8090/` | 家庭成员登录（初始账号：`willis` / `nami`，初密 `123456`，首次登录强制改密） |
| 知识库与账号管理台 (`/admin`) | `http://localhost:8088/admin` | 仅限 `admin` 角色（如 `willis`）登录访问 |
| MCP Server (SSE) | `http://localhost:8088/mcp/sse` | 免登录，供外部 AI 客户端接入 |
| Qdrant Dashboard | `http://localhost:6333/dashboard` | 底层向量库管理面板 |

---

## 文档导航

- [项目协作与文档治理规约 (`AGENTS.md`)](./AGENTS.md)
- [文档中心总目录 (`docs/README.md`)](./docs/README.md)
- [跨平台部署与运维排障指南 (`docs/guides/deployment.md`)](./docs/guides/deployment.md)
- [产品使用与多端 MCP 接入指南 (`docs/guides/user_guide.md`)](./docs/guides/user_guide.md)
- [需求规格说明书 (`docs/product/requirements.md`)](./docs/product/requirements.md)
- [功能规划与路线图 (`docs/product/roadmap.md`)](./docs/product/roadmap.md)
- [双端 UI/UX 设计规范 (`docs/product/ui_design.md`)](./docs/product/ui_design.md)
- [系统总体架构与详细设计 (`docs/architecture/system_design.md`)](./docs/architecture/system_design.md)
