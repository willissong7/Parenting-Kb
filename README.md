# Parenting Knowledge Base (本地育儿知识库与智能问诊助手)

基于 **Qdrant** + **LlamaIndex** + **Infinity GPU** + **`llama.cpp` (`Qwen3-8B-Q4_K_M`)** + **LangGraph** + **FastMCP** 构建的全本地化家庭育儿知识库与多用户 AI 问诊系统。全栈采用 **5 容器 Docker Compose** 编排，100% 本地运行、零云端数据外泄，提供：

- **育儿智能问答台 (`/chat`, `:8090`)**：参考 ChatGPT / Gemini / DeepSeek 的现代浅色对话体验（支持家庭多账号登录、首次强制改密、独立历史会话与独立宝宝档案隔离、显式 7 节点循证 RAG、可点击原文引用溯源、儿科急症与用药安全警示、深度思考切换、停止生成与 Markdown 导出）
- **知识库与账号管理台 (`/admin`, `:8088/admin`)**：管理员专属深空科技风控制台（60 秒 CPU/RAM/GPU 实时遥测波形、拖拽上传入库、版本化全量重刷与 Alias 零停机切换、混合检索调试台、家庭账号管理）
- **标准 MCP 服务 (`/mcp/sse` & Stdio)**：免登录供 Antigravity (`agy`)、Claude Code / Claude Desktop、Codex、OpenCode、Pi Agent 等外部 AI 客户端直接调用本地权威育儿知识库

---

## 硬件基线（实测）

- **内存**：32 GB RAM
- **显卡**：NVIDIA 16 GB VRAM（5 容器满载实测约 `12.6 / 16.0 GB`，预留约 3.4 GB 裕量）
- *其他显存规格（8 GB / 12 GB / 24 GB+ / 无独显）的备选模型与量化版对照表见 [部署指南附录](./docs/guides/deployment.md#附录不同显存规格下的模型选型与量化版推荐)。*

---

## 一键部署与日常运维

| 操作 | Windows (WSL2) | Linux |
| :--- | :--- | :--- |
| **首次一键部署**（含模型下载与健康检查） | `scripts\windows\deploy.bat` | `./scripts/linux/deploy.sh` |
| **开启局域网访问**（放行 8088 / 8090） | `scripts\windows\enable_lan_access.bat` | 默认监听 `0.0.0.0`（放行主机防火墙即可） |
| **日常启动** | `scripts\windows\start.bat` | `./scripts/linux/start.sh` |
| **日常停止** | `scripts\windows\stop.bat` | `./scripts/linux/stop.sh` |
| **仅下载离线模型** | `python scripts\common\download_models.py` | `python3 scripts/common/download_models.py` |
| **生成干净源码发布包** | `powershell -ExecutionPolicy Bypass -File scripts\windows\package_release.ps1` | — |

---

## 服务入口与初始账号

| 服务 | 访问地址 | 说明 |
| :--- | :--- | :--- |
| 育儿问答台 (`/chat`) | `http://localhost:8090/` | 家庭成员登录（初始账号：`willis` 管理员 / `nami` 成员，初密 `123456`，首次登录强制改密） |
| 知识库与账号管理台 (`/admin`) | `http://localhost:8088/admin` | 仅限 `admin` 角色（如 `willis`）登录访问 |
| MCP Server (SSE) | `http://localhost:8088/mcp/sse` | 免登录，供外部 AI 客户端接入 |
| Qdrant Dashboard | `http://localhost:6333/dashboard` | 底层向量库管理面板 |

> 同局域网手机或其他电脑只需将 `localhost` 替换为宿主机局域网 IP（Windows 下先运行 `scripts\windows\enable_lan_access.bat` 放行防火墙）。

---

## 文档导航

- [项目协作与文档治理规约 (`AGENTS.md`)](./AGENTS.md)
- [文档中心总目录 (`docs/README.md`)](./docs/README.md)
- [跨平台部署、模型选型与排障指南 (`docs/guides/deployment.md`)](./docs/guides/deployment.md)
- [产品使用与多端 MCP 接入指南 (`docs/guides/user_guide.md`)](./docs/guides/user_guide.md)
- [系统总体架构与详细设计 (`docs/architecture/system_design.md`)](./docs/architecture/system_design.md)
- [需求规格说明书 (`docs/product/requirements.md`)](./docs/product/requirements.md)
- [双端 UI/UX 设计规范 (`docs/product/ui_design.md`)](./docs/product/ui_design.md)
