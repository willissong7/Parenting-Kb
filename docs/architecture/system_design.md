# Parenting-KB 系统总体架构与详细设计

> **定位**：面向家庭自用的全本地化育儿知识库与多用户 AI 问诊系统，集成 **Qdrant 混合向量库**、**Infinity GPU 嵌入与重排引擎**、**`llama.cpp` 本地量化大模型**、**显式 7 节点 LangGraph 智能体**、**FastMCP 协议服务**与 **双端 Web 控制台**，实现 100% 本地闭环与零云端数据外泄。

---

## 1. 硬件基线与模型算力规划

系统面向 **32 GB RAM + NVIDIA 16 GB VRAM** 宿主机设计，5 容器全量运行时实测显存占用约 **12.6 / 16.0 GB**（预留 ~3.4 GB 裕量给 KV Cache、批处理与宿主机桌面渲染）：

| 组件 | 承载模型 / 规格 | 运行引擎 | 显存占用（实测） | 关键参数 |
| :--- | :--- | :--- | :---: | :--- |
| **稠密向量化** | `Qwen/Qwen3-Embedding-0.6B` | `infinity-models` (`:7997`) | ~4.2 GB（双模型合计） | `1024` 维 Cosine，支持 `.env` 切换 `4B` (`2560` 维) |
| **交叉编码重排** | `BAAI/bge-reranker-v2-m3` | `infinity-models` (`:7997`) | 计入上项 | Top-30 候选精排输出 Top-5，低置信阈值 `0.25` |
| **稀疏词法检索** | `jieba` + 儿科自定义词典 + Qdrant IDF | `kb-server` / `qdrant` (CPU) | 0 GB | 精确命中医学专词（如对乙酰氨基酚、热性惊厥） |
| **本地量化大模型** | `Qwen3-8B-Q4_K_M.gguf` | `llama.cpp:server-cuda` (`:8081`) | ~8.4 GB | `8192` 上下文、`--jinja`、实测 ~49 tok/s，支持 `/no_think` |

---

## 2. 系统运行机制全景架构

全系统划分为**终端与协议接入**、**应用编排与智能体中枢**、**本地 GPU 推理集群**、**本地持久化存储与资产底座**四大功能域，覆盖离线文档入库、在线混合检索、7 节点智能体流式问诊与多用户鉴权代理四条主干链路：

![Parenting-KB 全本地育儿知识库与智能体运行机制全景架构](./images/system_architecture.svg)

### 2.1 容器服务清单（5 容器 Docker Compose 编排）

| 服务名 | 容器名 | 宿主机端口 | 核心职责 | 核心技术栈 |
| :--- | :--- | :--- | :--- | :--- |
| **`qdrant`** | `parenting_kb_qdrant` | `6333` / `6334` | 存储 Dense + Sparse 双路向量与 14 字段 Payload；执行原生 RRF 混合召回、元数据过滤与 Alias 原子切换 | `qdrant/qdrant` (Rust) |
| **`infinity-models`** | `parenting_kb_infinity` | `7997` | 单容器 GPU 托管 Embedding 与 Reranker 双模型，提供高吞吐异步批处理推理接口 | `michaelf34/infinity`、PyTorch/CUDA、`transformers` |
| **`llm-server`** | `parenting_kb_llm` | `8081` | 本地量化大模型推理服务，暴露标准 OpenAI 兼容接口（`/v1/chat/completions`），严禁引入 Ollama | `ghcr.io/ggml-org/llama.cpp:server-cuda` |
| **`kb-server`** | `parenting_kb_server` | `8088` | 1. 混合检索与父子自动合并中枢<br>2. FastMCP 服务（`/mcp/sse` + Stdio）<br>3. IAM 认证中心（独占 `auth.db`）与 `/admin` 控制台、后台异步入库调度 | Python 3.11、FastAPI、FastMCP、LlamaIndex、`jieba`、`aiosqlite` |
| **`kb-agent`** | `parenting_kb_agent` | `8090` | 1. 显式 7 节点 LangGraph 育儿智能体与 SSE 流式服务<br>2. 会话与宝宝档案持久化（独占 `agent_chat.db`），单向调 `kb-server` 鉴权<br>3. 浅色 `/chat` 育儿问答台 | Python 3.11、FastAPI、LangGraph、`langchain-openai`、`aiosqlite` |
| **`kb_ingest`** | *(共用模块 / CLI Profile)* | 无 | 多格式文档解析、表格保护、父子分块、增量写入与蓝绿重刷，被 `kb-server` 后台 Worker 与离线 CLI 复用 | `PyMuPDF`、`ebooklib`、`python-docx`、`qdrant-client` |

### 2.2 源码目录职责边界

```text
src/
├── kb_common/     # 公共配置、Pydantic 模型、Sparse 稀疏编码、Qdrant 别名管理、异步任务与硬件遥测
├── kb_ingest/     # 文档解析（PDF/EPUB/DOCX/MD）、表格保护与父子切片、增量/全量入库引擎与 CLI
├── kb_server/     # 混合检索服务、Infinity 客户端、FastMCP 服务、/admin 后端（含鉴权代理）与前端
└── kb_agent/      # 7 节点 LangGraph 状态机、儿科安全护栏、SQLite 多用户仓储、/chat 后端与前端
```

---

## 3. 混合检索与向量库精细化设计（Qdrant + LlamaIndex）

### 3.1 Collection Alias 蓝绿零停机重刷
- 在线服务统一面向固定别名 **`parenting_kb`** 读写，物理 Collection 按版本命名（`parenting_kb_v1`、`parenting_kb_v2`...）。
- 当切换向量模型（如 `0.6B -> 4B`）或调整切分策略时，`kb_ingest` 在后台新建目标 Collection 全量写入，校验通过后通过 Qdrant `update_collection_aliases` 原子切换别名，实现**零停机、无新旧向量混杂**。

### 3.2 Parent-Child 父子分块与表格保护
- **子块（Child Node，约 280 字，重叠 50 字）**：前置注入 `[书名 - 章节路径]` 上下文，生成 `dense` + `sparse` 双路向量存入 Qdrant，用于高精度召回。
- **父块（Parent Node，约 1000 字完整小节或完整表格）**：通过 `parent_id` 关联，检索命中子块后按 `parent_id` 去重还原完整 `parent_text`，送入 `bge-reranker-v2-m3` 精排。
- **表格保护**：解析器自动识别用药剂量表、生长发育百分位表等结构化表格，整表保留为独立节点（`is_table=true`），不被滑窗截断。
- **月龄过滤容错**：按 `age_stage` 过滤时自动采用 `IN [目标月龄, "通用"]`，避免漏召回通用儿科护理指南。

### 3.3 Qdrant 向量与 14 字段 Payload Schema

每条 Point 包含两路命名向量：`dense`（Cosine，`1024` / `2560` 维）与 `sparse`（`Modifier.IDF` 词频稀疏向量），以及以下 14 个标准 Payload 字段：

| 字段名 | 类型 | 建索引 | 含义与设计用途 |
| :--- | :--- | :---: | :--- |
| `doc_id` | `string` | `KEYWORD` | 文档级 SHA-256 ID，同一本书所有切片共享，用于整本删除与增量查重 |
| `node_id` | `string` | `KEYWORD` | 子块级确定性 UUID（与 Qdrant Point ID 一致），保证幂等写入不重复 |
| `parent_id` | `string` | `KEYWORD` | 父段落 ID，同一父段落拆出的多个子块共享该 ID，用于合并去重 |
| `parent_text` | `string` | 否 | 完整父段落原文（800~1200 字或完整表格），供 Rerank 精排与上下文生成 |
| `source` | `string` | `KEYWORD` | 来源书名（如 `崔玉涛育儿百科`），用于按书过滤与引用溯源 |
| `file_name` | `string` | 否 | 原始文件名，用于 `/admin` 重新刷入定位本地文件 |
| `doc_type` | `string` | 否 | 文档格式（`pdf` / `epub` / `md` / `docx` / `txt`） |
| `chapter_path` | `string` | 否 | 目录树提取的章节层级路径，用于前缀注入与来源展示 |
| `page_number` | `integer` | 否 | 原书页码，用于前端引用胶囊标注 `P.xxx` |
| `age_stage` | `string[]` | `KEYWORD` | 适用月龄段标签数组（`0-3月` / `3-6月` / `6-12月` / `1-3岁` / `3岁以上` / `通用`） |
| `category` | `string` | `KEYWORD` | 主题分类（`疾病护理` / `喂养` / `睡眠` / `生长发育` / `疫苗` / `综合育儿`） |
| `is_table` | `boolean` | 否 | 标识该片段是否为被保护的完整表格 |
| `created_at` | `string` | 否 | 入库时间戳（ISO 8601） |
| `_node_content` / `_node_type` | `string` | 否 | LlamaIndex 内置子块序列化字段（实际用于向量检索的小块文本） |

---

## 4. 显式 7 节点 LangGraph 智能体编排（`kb-agent`）

### 4.1 状态机流转拓扑

```mermaid
flowchart TD
    START(["用户输入 + 个人宝宝档案 + 会话上下文"]) --> N1["1. intent_router (意图分诊与高危预检)"]
    N1 -->|"chitchat (日常寒暄)"| N5["5. context_budget (长上下文裁剪)"]
    N1 -->|"parenting_rag / emergency_redflag"| N2["2. query_rewrite (多轮指代消解与检索词改写)"]
    N2 --> N3["3. mcp_retrieve (MCP 混合检索与重排)"]
    N3 --> N4["4. evidence_grader (CRAG 证据评估与熔断)"]
    N4 -->|"低置信/空命中 且 attempts < 2 (放宽过滤重写)"| N2
    N4 -->|"高置信命中 或 attempts >= 2 (熔断保底)"| N5
    N5 --> N6["6. answer_gen (流式回答生成)"]
    N6 --> N7["7. safety_guard (儿科急症红旗 + 处方剂量合规校验)"]
    N7 --> END(["结构化 SSE 推送 + SQLite 持久化"])
```

### 4.2 核心节点职责与状态模型 `ParentingAgentState`

1. **`intent_router`**：确定性规则分诊（`chitchat` / `parenting_rag` / `emergency_redflag`），前置识别 6 类儿科高危红旗指征（惊厥/抽搐、呼吸异常、意识/精神危象、重度脱水、超高热、误服/异物/外伤，以及 `0-3月` 小婴儿发热）。
2. **`query_rewrite`**：多轮追问或重试时，调用轻量 `/no_think` 改写器结合近期对话与个人宝宝档案，将口语/代词问句还原为独立医学检索词；首轮简短清晰问句直接快通以降低延迟。
3. **`mcp_retrieve`**：通过 MCP `ClientSession` 调用 `kb-server` 的 `search_parenting_kb`；第 1 次按个人宝宝月龄精准检索（`top_k=5`），若进入 CRAG 第 2 次重试则自动放宽 `age_stage` 并扩大 `top_k=8`。
4. **`evidence_grader`**：解析结构化引用片段（书名/章节/页码/得分/原文），校验置信度并执行硬熔断（`MAX_RETRIEVAL_ATTEMPTS = 2`）；熔断后仍无可靠依据时置 `low_confidence=True`，强制触发保守拒答约束。
5. **`context_budget`**：按最近 6 轮、最大 4200 字符预算裁剪历史对话，并剔除历史冗长检索原文，保障稳定运行在 `Qwen3-8B` 的 `8192` 上下文窗口内。
6. **`answer_gen`**：流式调用 `llama.cpp` 生成循证回答，并通过增量 `<think>` 拆分器将深度思考内容与正文 Markdown 实时分离。
7. **`safety_guard`**：输出后置确定性校验，对命中红旗急症或包含具体药物/剂量表述的回答签发独立结构化 `safety_alert` 临床警示卡片，并在正文漏提就医指示时自动兜底追加就医警示。

### 4.3 结构化 SSE 事件协议（`POST /api/v1/chat/stream`）

| 事件 `type` | 核心载荷 | 前端呈现 |
| :--- | :--- | :--- |
| `meta` | `session_id`, `title`, `user_message_id` | 绑定当前会话与标题 |
| `step` | `node`, `status`, `label`, `detail` | 实时推理轨迹折叠条 |
| `citations` | `items[]`（书名/章节/页码/得分/原文） | 回答底部可点击引用胶囊与原文弹窗 |
| `thinking` | `content` | 可折叠「深度思考过程」区块 |
| `token` | `content` | 主回答 Markdown 流式渲染 |
| `safety_alert` | `alerts[]`（`critical` / `warning`） | 独立临床红/琥珀警示卡片 |
| `done` | `session_id`, `message_id`, `title`, `latency_ms` | 结束流式并更新侧栏与耗时 |
| `error` | `message` | 异常提示 |

---

## 5. 多用户认证、数据隔离与双 SQLite 分治存储架构

### 5.1 按域分治与纯单向依赖（消除循环依赖）
系统将不同领域的状态物理拆分为两个独立 SQLite 文件，每个容器只写自己的数据库文件，零跨容器文件共享、零写锁冲突：
- **IAM 认证域（`data/server/auth.db`）**：由 `kb-server` 独占读写，承载 `users` 与 `auth_tokens`。`/admin` 登录、鉴权、改密与家庭账号管理均本地直读直写，**即使 `kb-agent` 停机，`/admin` 与 `/mcp/sse` 仍 100% 独立可用**。
- **对话与档案域（`data/agent/agent_chat.db`）**：由 `kb-agent` 独占读写，承载 `chat_sessions`、`chat_messages`、`baby_profiles`。`kb-agent` 沿既有单向依赖调用 `kb-server:8000/api/v1/auth/*` 完成登录与 Token 校验。
- `/mcp/sse` 与 `/health` 保持免登录，确保外部 MCP 客户端零侵入接入。

### 5.2 双库五表实体关系模型

```mermaid
erDiagram
    users ||--o{ auth_tokens : "auth.db (kb-server独占)"
    chat_sessions ||--o{ chat_messages : "agent_chat.db (kb-agent独占)"
    users ||--o{ chat_sessions : "user_id 逻辑隔离"
    users ||--o| baby_profiles : "id=user_id 逻辑隔离"

    users {
        TEXT id PK
        TEXT username UK
        TEXT display_name
        TEXT password_hash
        TEXT role "admin | member"
        INTEGER is_active
        INTEGER must_change_password
        TEXT last_login_at
        TEXT created_at
    }

    auth_tokens {
        TEXT token PK
        TEXT user_id FK
        TEXT expires_at
        TEXT created_at
    }

    baby_profiles {
        TEXT id PK "等于 user_id"
        TEXT name
        TEXT age_stage
        TEXT birth_date
        TEXT weight_kg
        TEXT allergies
        TEXT feeding_mode
        TEXT notes
        TEXT updated_at
    }

    chat_sessions {
        TEXT id PK
        TEXT user_id
        TEXT title
        INTEGER pinned
        TEXT collection_name
        TEXT created_at
        TEXT updated_at
    }

    chat_messages {
        TEXT id PK
        TEXT session_id FK
        TEXT role
        TEXT content
        TEXT thinking
        TEXT citations_json
        TEXT trace_json
        TEXT safety_alerts_json
        TEXT feedback
        INTEGER latency_ms
        TEXT created_at
    }
```

### 5.3 安全认证与隔离约束
- **密码与令牌**：Python 标准库 `hashlib.scrypt` + 16 字节随机盐 + 常量时间比对；30 天持久化令牌同时兼容 `HttpOnly Cookie` 与 `Bearer Token`。
- **初始家庭账号与首次强改密**：首次启动自动初始化 `willis`（爸爸 / `admin`）与 `nami`（妈妈 / `member`），初始密码均为 `123456` 且 `must_change_password=1`；未修改初始密码前，前后端双重拦截所有业务接口（返回 `403 PASSWORD_CHANGE_REQUIRED`）。
- **严格用户级隔离**：`chat_sessions` 与 `baby_profiles` 均按 `user_id` 强隔离，查询层强制过滤 `user_id != ''`；`/admin` 仅限 `admin` 角色访问，并禁止禁用或删除系统最后一名活跃管理员。

---

## 6. 离线入库与外部 MCP 协同机制

### 6.1 异步非阻塞入库与运维任务
`kb-server` 将文件上传入库、目录增量扫描、单书重刷与全量蓝绿重刷全部封装为后台异步任务（`TaskManager`），请求立即返回 `task_id` 并通过 `/api/v1/admin/tasks` 实时上报进度，不阻塞在线检索与 MCP 调用。

### 6.2 外部 MCP 工具契约
`kb-server` 通过 FastMCP（SSE `/mcp/sse` + Stdio `python -m kb_server.mcp_stdio`）对外暴露两个标准工具：
- `search_parenting_kb(query, collection_name?, age_stage?, category?, source?, top_k=5)`：返回带来源书名、章节路径、页码、得分与完整父段落的格式化证据，低置信时附加 `[LOW_CONFIDENCE]` 警示标记。
- `list_kb_sources()`：列出当前活跃知识库已收录的全部文档、片段数量及覆盖分类。

> 详细部署排障与多端 MCP 接入配置参见 [部署指南](../guides/deployment.md) 与 [使用指南](../guides/user_guide.md)；双端界面交互规范参见 [双端 UI/UX 设计规范](../product/ui_design.md)。
