# 跨平台一键部署与运维排障指南

本指南覆盖 **Windows（Docker Desktop）**、**WSL2** 与 **Linux** 三类环境的完整部署流程、离线模型拉取、发布打包及常见排障方案。

---

## 1. 硬件与软件基线

| 维度 | 推荐配置 | 实测资源占用 |
| :--- | :--- | :--- |
| **系统内存** | 32 GB RAM（最低 16 GB） | 5 容器常态约 6~8 GB |
| **显卡（GPU）** | NVIDIA 16 GB VRAM（如 RTX 4060 Ti 16G） | 满载约 **12.6 / 16.0 GB**（预留 ~3.4 GB 裕量） |
| **磁盘空间** | 25 GB+ 可用空间 | 3 个模型合计 ~8.5 GB + 容器镜像 ~10 GB |
| **容器运行时** | Docker Engine / Docker Desktop + Docker Compose v2 + NVIDIA Container Toolkit | 支持 CUDA GPU 直通 |

### 显存占用明细（5 容器全开实测）

| 容器 | 端口 | 承载组件 / 模型 | 显存占用 |
| :--- | :--- | :--- | :--- |
| `parenting_kb_qdrant` | `:6333`, `:6334` | Qdrant 混合向量库 | 0 GB（CPU） |
| `parenting_kb_infinity` | `:7997` | `Qwen3-Embedding-0.6B` + `bge-reranker-v2-m3` | ~4.2 GB |
| `parenting_kb_llm` | `:8081` | `llama.cpp` + `Qwen3-8B-Q4_K_M.gguf`（8192 上下文） | ~8.4 GB |
| `parenting_kb_server` | `:8088` | FastAPI + FastMCP + `/admin` | 0 GB（CPU） |
| `parenting_kb_agent` | `:8090` | 7 节点 LangGraph + `/chat` + SQLite | 0 GB（CPU） |

---

## 2. 一键部署（推荐）

### 2.1 Windows（Docker Desktop）

1. 确保已安装并启动 **Docker Desktop**（设置中开启 WSL2 后端与 GPU 支持），且本机已安装 Python 3.10+。
2. 双击或命令行运行一键部署脚本：
   ```powershell
   # 方式 A：双击脚本或 CMD 执行
   scripts\deploy.bat

   # 方式 B：PowerShell 执行（如已手动下载好模型，可加 -SkipModels）
   powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1
   ```
3. 日常启停：
   - 启动服务：`scripts\start.bat`
   - 停止服务：`scripts\stop.bat`（所有向量数据、模型与聊天记录均保留在 `data/` 目录）

### 2.2 Linux / WSL2

```bash
chmod +x scripts/*.sh
./scripts/deploy.sh

# 如已提前准备好 data/models/ 下的模型，可跳过下载：
./scripts/deploy.sh --skip-models
```

日常启停：
```bash
./scripts/start.sh
./scripts/stop.sh
```

---

## 3. 离线模型下载与目录结构

一键脚本会自动调用 `scripts/download_models.py` 从国内 **ModelScope** 高速拉取全部 3 个模型（幂等设计，已存在自动跳过）：

```bash
python scripts/download_models.py
```

下载完成后 `data/models/` 目录结构如下：

```text
data/models/
├── embedding/
│   └── Qwen/
│       └── Qwen3-Embedding-0.6B/    # 向量化模型
├── reranking/
│   └── BAAI/
│       └── bge-reranker-v2-m3/      # 重排模型
└── llm/
    └── Qwen/
        └── Qwen3-8B-Q4_K_M.gguf     # 本地量化推理大模型 (~5.03 GB)
```

---

## 4. 打包干净源码分发包

如需将项目拷贝到另一台机器部署，可运行打包脚本生成不含 `.venv`、模型大文件、向量库和个人聊天数据库的轻量 `.zip` 包：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\package_release.ps1
```

产物输出至 `dist/parenting-kb-release-<日期>.zip`。在新机器解压后直接运行 `scripts\deploy.bat` 或 `./scripts/deploy.sh` 即可完整拉起。

---

## 5. 数据备份与迁移

所有持久化数据集中存放在 `data/` 下：

| 路径 | 数据内容 | 备份建议 |
| :--- | :--- | :--- |
| `data/agent/agent_chat.db` | 家庭账号、Token、独立会话历史、宝宝档案 | 定期拷贝备份（先执行 `stop` 再拷贝最佳） |
| `data/qdrant/` | Qdrant 向量索引与 Collection 别名 | 可直接拷贝，也可随时由 `data/raw_docs/` 重新入库 |
| `data/raw_docs/` | 原始 PDF / EPUB / DOCX / MD 育儿书籍 | 建议保留原始电子书副本 |

---

## 6. 常见排障手册

### Q1：WSL2 拉取 Docker 镜像或 HTTPS 请求报 `TLS handshake timeout`
**原因**：部分 Windows 网络环境下 WSL2 `eth0` 默认 `MTU=9000`（巨帧），导致外网 TLS 握手丢包。  
**解决**：
```bash
sudo ip link set dev eth0 mtu 1350
# 并在 /etc/docker/daemon.json 中添加 "mtu": 1350 后重启 Docker
```

### Q2：`ghcr.io/ggml-org/llama.cpp:server-cuda` 拉取极慢或超时
**解决**：部署脚本已内置南京大学 GHCR 镜像源自动加速，也可手动执行：
```bash
docker pull ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda
docker tag ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda ghcr.io/ggml-org/llama.cpp:server-cuda
```

### Q3：端口冲突（`8088` / `8090` / `8081` / `7997` / `6333` 被占用）
**解决**：在 `docker-compose.yml` 中修改宿主机映射端口（左侧端口，如将 `"8088:8000"` 改为 `"18088:8000"`），容器内部通信端口保持不变。

### Q4：查看服务运行状态与日志
```bash
docker compose ps
docker compose logs -f kb-agent
docker compose logs -f kb-server
docker compose logs -f llm-server
```

### Q5：局域网内手机或其他电脑无法访问 `/chat` (`:8090`) 或 `/admin` (`:8088`)
**原因**：应用容器默认已监听 `0.0.0.0:8088` 与 `0.0.0.0:8090`，但在 Windows 下受两层网络拦截：
- **WSL2 Mirrored（镜像网络）模式**：Windows 的 **Hyper-V 防火墙**默认丢弃所有发往 WSL2 的非回环入站流量（`DefaultInboundAction=Block`）；
- **WSL2 NAT 模式 / Docker Desktop**：Windows 防火墙默认拦截外部入站，且 NAT 模式需配置 `netsh portproxy`。

**解决**：直接双击或运行一键局域网放行脚本（会自动弹窗申请管理员权限，放行 Windows 防火墙 + Hyper-V 防火墙，并在 NAT 模式下自动补配转发）：
```powershell
scripts\enable_lan_access.bat
```
放行后，同局域网设备访问 `http://<本机局域网IP>:8090/` 与 `http://<本机局域网IP>:8088/admin` 即可使用。

---

## 附录：不同显存规格下的模型选型与量化版推荐

不同部署环境的 NVIDIA 显卡显存容量差异较大，可按自身显存总量参考以下三张选型表，通过修改 `.env` 中的模型路径与参数灵活适配（均基于 `infinity-models` + `llama.cpp` 推理引擎）。

### A.1 按显卡显存分档的整套组合推荐

| 显卡显存档位 | 典型显卡 | Embedding 推荐 | Reranker 推荐 | 本地 LLM (`llama.cpp` GGUF) 推荐 | 预计总显存占用 | 备注说明 |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **8 GB VRAM** | RTX 3060 Ti / 4060 8G | `Qwen3-Embedding-0.6B` | `bge-reranker-base`（或关闭重排） | `Qwen3-4B-Q4_K_M.gguf`（上下文 `-c 4096`） | ~6.5~7.5 GB | 紧凑入门档，建议降低 `llm-server` 上下文至 `4096` 防 OOM |
| **12 GB VRAM** | RTX 3060 12G / 4070 12G | `Qwen3-Embedding-0.6B` | `bge-reranker-v2-m3` | `Qwen3-4B-Q5_K_M.gguf` 或 `Qwen3-8B-Q3_K_M.gguf` | ~9.0~10.5 GB | 优先选 `Qwen3-4B-Q5_K_M`（精度稳、速度快），或 `8B-Q3_K_M` 换取更强知识面 |
| **16 GB VRAM（默认基线）** | RTX 4060 Ti 16G / 4080 16G | `Qwen3-Embedding-0.6B` | `bge-reranker-v2-m3` | **`Qwen3-8B-Q4_K_M.gguf`**（上下文 `-c 8192`） | **~12.6 GB（实测）** | **综合性价比首选**，中文育儿理解与工具调用均衡，预留 ~3.4 GB 显存裕量 |
| **24 GB+ VRAM** | RTX 3090 / 4090 / 5090 | `Qwen3-Embedding-4B` | `bge-reranker-v2-m3` | `Qwen3-14B-Q4_K_M.gguf` 或 `Qwen3-8B-Q8_0.gguf` | ~18~21 GB | 高精度独占档，可开启 `4B` 向量模型（2560 维）+ 14B 大模型 |
| **无独立显卡 / 仅 CPU** | 轻薄本 / NAS / 仅核显 | `Qwen3-Embedding-0.6B` (CPU) | 关闭重排（`use_rerank=false`） | 接入外部 OpenAI 兼容 API（如 DeepSeek / Qwen 云端 API） | 0 GB VRAM | 修改 `.env` 中 `LLM_BASE_URL` 指向外部兼容接口即可免本地 GPU 运行 |

---

### A.2 本地量化大模型 (`llama.cpp` GGUF) 备选清单

| 模型与量化版 | 磁盘体积 | 显存占用（含 8192 KV Cache） | 推理特点与适用场景 |
| :--- | :---: | :---: | :--- |
| **`Qwen3-8B-Q4_K_M.gguf`** *(默认)* | ~5.0 GB | ~8.4 GB | **16 GB 显卡首选**：4-bit 混合量化精度损失极小，中文与工具调用综合最强，支持 `/no_think` 极速与深度思考双模式 |
| `Qwen3-8B-Q5_K_M.gguf` | ~5.8 GB | ~9.3 GB | 较 `Q4_K_M` 精度略高，16 GB 显卡余量较紧（约留 2 GB），适合关闭桌面高显存应用时使用 |
| `Qwen3-8B-Q3_K_M.gguf` | ~4.1 GB | ~7.2 GB | 12 GB 显卡尝鲜 8B 模型的折中方案，长文本复杂指令稳定性略逊于 `Q4_K_M` |
| `Qwen3-4B-Q4_K_M.gguf` | ~2.5 GB | ~4.2 GB | **8 GB / 12 GB 显卡主力**：响应极快、显存极省，日常育儿知识库问答完全可用 |
| `Qwen3-4B-Q5_K_M.gguf` | ~2.9 GB | ~4.8 GB | 12 GB 显卡高裕量优选，在极快推理与较高质量间取得最佳平衡 |
| `Qwen3-14B-Q4_K_M.gguf` | ~9.0 GB | ~12.5 GB | **24 GB 显卡进阶首选**：多轮复杂症状梳理与深度思考能力显著提升 |
| `GLM-4-9B-0414-Q4_K_M.gguf` | ~5.7 GB | ~9.0 GB | 中文表达自然，备选方案（需注意其工具调用模板与 Qwen3 略有差异） |

> **GGUF 量化后缀速查**：
> - `Q4_K_M`：生产环境最均衡的 4-bit K-Quant 方案（速度、显存与精度黄金平衡点）；
> - `Q5_K_M` / `Q6_K` / `Q8_0`：显存充裕时可提升精度，但显存占用与生成耗时线性上升；
> - `Q3_K_M` / `Q2_K`：仅建议显存极度受限时临时使用，过低量化易导致引用编造或格式错乱。

---

### A.3 Embedding 与 Reranker 模型备选清单

| 类别 | 模型 | 向量维度 | 显存占用 | 备注与切换注意事项 |
| :--- | :--- | :---: | :---: | :--- |
| **Embedding** | **`Qwen/Qwen3-Embedding-0.6B`** *(默认)* | `1024` | ~1.8 GB | 同量级中文语义检索 SOTA，支持 32K 上下文，强烈推荐 |
| **Embedding** | `Qwen/Qwen3-Embedding-4B` | `2560` | ~8.5 GB | 24 GB 显卡可选升级；**切换后必须同步修改 `.env` 中的 `EMBEDDING_DIM=2560` 并在 `/admin` 执行全量重刷** |
| **Embedding** | `BAAI/bge-m3` | `1024` | ~2.2 GB | 老牌多语言均衡备选，与 `Qwen3-Embedding-0.6B` 同维，切换后同样需全量重刷 |
| **Reranker** | **`BAAI/bge-reranker-v2-m3`** *(默认)* | — | ~2.4 GB | 中文及中英混合医学术语精排效果极佳，强烈推荐 |
| **Reranker** | `BAAI/bge-reranker-base` | — | ~1.1 GB | 8 GB 显卡轻量化替代方案，显存减半 |

### A.4 切换模型的操作步骤

1. 将新模型放入标准目录（`data/models/{embedding|reranking|llm}/{厂商}/{模型名}`）。
2. 修改 `.env` 中对应的 `INFINITY_EMBEDDING_PATH`、`INFINITY_RERANKER_PATH`、`LLM_MODEL_PATH`（若换了 Embedding 维度需同步更新 `EMBEDDING_DIM`）。
3. 执行 `docker compose up -d` 重建相关容器。
4. **仅更换 LLM 或 Reranker 无需重刷向量库**；若更换了 **Embedding 模型**，需登录 `/admin` 控制台执行一次「全量重刷」并原子切换别名。
