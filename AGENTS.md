# Parenting-KB 项目级 Agent 协作规约 (AGENTS.md)

> 本文件为 `parenting-kb` 仓库的统一工程宪章与文档治理规范。任何 Agent（或协作者）在本项目中开展设计、编码、文档编写与运维部署时，均须严格遵守以下约定。

---

## 一、项目定位与核心技术栈红线

- **目标**：面向家庭自用的全本地化育儿知识库与 AI 问诊助手，支持外部 MCP 客户端接入与 Web 双端体验。
- **硬件基线**：32 GB RAM + NVIDIA 16 GB VRAM（实测 5 容器满载显存占用约 12.6 GB）。
- **锁定技术栈（5 容器 Docker Compose 编排）**：
  1. `qdrant`（`:6333/:6334`）：Dense + Sparse IDF BM25 混合向量库，通过 Collection Alias（默认 `parenting_kb`）实现蓝绿零停机重刷。
  2. `infinity-models`（`:7997`）：GPU 推理引擎，承载 `Qwen/Qwen3-Embedding-0.6B` + `BAAI/bge-reranker-v2-m3`。
  3. `llm-server`（`:8081`）：基于 `ghcr.io/ggml-org/llama.cpp:server-cuda` 部署 `Qwen3-8B-Q4_K_M.gguf`（OpenAI 兼容接口）。**红线：本项目严禁引入或改用 Ollama**。
  4. `kb-server`（`:8088`）：FastAPI + FastMCP（`/mcp/sse` + Stdio）+ `/admin` 知识库与账号管理后台。
  5. `kb-agent`（`:8090`）：显式 7 节点 LangGraph `StateGraph` 育儿智能体 + 浅色 `/chat` 问答台 + SQLite 持久化。

---

## 二、代码目录与跨服务架构边界

```text
src/
├── kb_common/     # 公共配置、Pydantic 模型、Sparse 向量编码、Qdrant 别名管理、任务/硬件遥测
├── kb_ingest/     # 文档解析（PDF/EPUB/DOCX/MD）、父子切片、增量/全量向量化入库引擎与 CLI
├── kb_server/     # 混合检索、Infinity 客户端、FastMCP 服务、/admin 后端与静态控制台
└── kb_agent/      # 7 节点 LangGraph 状态机、儿科安全护栏、SQLite 多用户仓储、/chat 后端与前端
```

- **双 SQLite 按域分治与单向依赖红线**：
  - `data/server/auth.db`（`users`、`auth_tokens`，IAM 认证与账号域）**仅允许 `kb-server` 单容器独占读写**；
  - `data/agent/agent_chat.db`（`chat_sessions`、`chat_messages`、`baby_profiles`，对话与宝宝档案域）**仅允许 `kb-agent` 单容器独占读写**；
  - 服务间保持**纯单向依赖（`kb-agent` → `kb-server`）**：`kb-agent` 通过内网 `kb-server:8000` 完成 MCP 检索与 Token 鉴权；`kb-server` 零反向依赖 `kb-agent`，严禁跨容器直连对方的 SQLite 文件。
- **数据隔离红线**：会话历史（`chat_sessions`）与宝宝档案（`baby_profiles`）均按 `user_id` 严格隔离，且查询层强制排除 `user_id = ''` 的无主记录；`/mcp/sse` 与 `/health` 保持免登录。

---

## 三、标准化文档目录与治理规范

所有项目文档统一收口于 `docs/`，严格按职责分为 3 个目录：

```text
docs/
├── README.md                    # 文档中心总导航（新增或调整文档时同步更新）
├── product/                     # 产品需求与界面设计
│   ├── requirements.md          # 需求规格说明书
│   └── ui_design.md             # /admin 暗色控制台 & /chat 浅色对话台 UI 规范
├── architecture/                # 系统总体架构与运行机制设计
│   ├── system_design.md         # 完整系统架构设计（含检索、7 节点智能体、多用户认证与全景架构图）
│   └── images/                  # 架构图 SVG 及矢量拓扑资产
└── guides/                      # 部署、运维与终端用户手册
    ├── deployment.md            # 跨平台一键部署与排障指南
    └── user_guide.md            # 产品使用与多端 MCP 接入教程
```

### 文档编写硬规约
1. **只保留最新形态（严禁过程稿与老版本残留）**：
   - 每个主题仅维护一份现行权威文档，**严禁使用 `_v2` / `_v3` / `_v4` 等版本号后缀**，**不设立 `archive/` 归档目录**；
   - 更新设计时直接在原文档原地覆盖为最新形态，**严禁在文档中残留旧版本对比、演进复盘、“待 Review 确认”或废弃方案痕迹**（历史记录交由 Git 管理）。
2. **语言与图表规范**：正文与注释统一使用中文，技术术语/命令/代码使用英文；所有 Mermaid 图表严格遵守 **Mermaid v11.x** 语法（含特殊字符的节点标签加双引号，禁止使用保留关键字作裸 ID）。
3. **代码与文档同步**：修改核心架构、端口、接口协议或数据库表结构时，必须在同一任务内同步更新 `docs/architecture/` 下对应权威文档。

---

## 四、双端 UI 视觉与前端工程红线

| 端 | 路由 | 视觉基线 | 关键约束 |
| :--- | :--- | :--- | :--- |
| 管理后台 | `:8088/admin` | 深空暗色工业科技风（青 `#22d3ee` / 蓝 `#3b82f6` / 翠绿 `#10b981` / 琥珀 `#f59e0b`） | **严禁紫色/粉色**；所有长列表必须限高滚动或分页搜索；仅 `admin` 角色登录可访问 |
| 育儿问答台 | `:8090/` | 现代浅色阅读风（纯白 `#FFFFFF` + 柔雾灰侧栏 `#F8FAFC` + 晴空蓝 `#2563EB`） | 参考 ChatGPT / Gemini / DeepSeek；输入框下方**不暴露底层 Collection 选择器**；支持登录与首次强制改密 |

- **前端可靠性硬要求**：
  - Alpine.js 中更新数组元素必须通过响应式引用（如 `this.messages[idx]`），严禁修改 push 前的脱离 Proxy 局部变量；
  - `<head>` 中 `alpinejs` 必须优先 `defer`，非核心图表/粒子/图标脚本必须 `async` 或内联 SVG，严禁阻塞首屏渲染；
  - 文本输入框提交回车事件必须检查 `event.isComposing`，防止中文输入法选词误发。

---

## 五、研发流程与四步验证门禁

1. **先设计评审，后编码实现**：新增 Epic 或重大模块重构前，必须先输出设计方案并经用户确认，严禁跳过评审直接大改代码。
2. **后端验证门禁**：任何 Python 代码改动后，必须执行 `.venv\Scripts\pytest.exe tests -q` 确保全部单元测试通过。
3. **前端验证门禁**：任何 `admin.html` / `chat.html` 改动后，**严禁仅靠 `curl` 后端接口即宣告验收通过**，必须通过真实无头浏览器（Edge/Chrome CDP）打开页面校验实际 DOM 渲染与 **零 JS 运行时异常**。
4. **交付洁净度**：测试产生的临时会话、测试账号与临时文件必须在验收完成后清理干净，保持生产数据与初始账号状态洁净。
