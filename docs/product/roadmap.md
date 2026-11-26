# Parenting-KB 功能规划与路线图

---

## 一、核心交付模块状态总览

| 模块 | 核心能力 | 关联文档 | 状态 |
| :--- | :--- | :--- | :---: |
| **核心知识库引擎** | Qdrant Dense + Sparse IDF BM25 混合检索、父子切片、Infinity GPU (`Qwen3-Embedding-0.6B` + `bge-reranker-v2-m3`)、Collection Alias 蓝绿零停机重刷、FastMCP (`/mcp/sse` + Stdio) | [系统总架构设计](../architecture/system_design.md) | ✅ 已完成 |
| **管理控制台 (`/admin`)** | 深空暗色工业科技风控制台、60 秒 CPU/RAM/GPU 实时遥测波形、拖拽上传入库、分页检索文档管理、版本化全量重刷、多集合检索调试台、管理员登录鉴权与家庭账号管理 | [双端 UI 规范](./ui_design.md) | ✅ 已完成 |
| **育儿智能问答台 (`/chat`)** | `llama.cpp` CUDA 部署 `Qwen3-8B-Q4_K_M`、显式 7 节点 LangGraph 状态机（意图分诊/指代消解/CRAG 熔断/上下文裁剪/儿科急症与用药安全护栏）、浅色现代对话界面、家庭多用户登录/首次强制改密与会话/档案严格隔离 | [系统总体架构设计](../architecture/system_design.md) | ✅ 已完成 |
| **跨平台一键部署与文档体系** | Windows (`deploy.bat`/`deploy.ps1`) 与 Linux/WSL2 (`deploy.sh`) 一键部署启停、ModelScope 离线模型拉取、干净源码打包脚本、运维排障手册与多端 MCP 接入指南 | [部署指南](../guides/deployment.md) · [使用指南](../guides/user_guide.md) | ✅ 已完成 |

---

## 二、硬件与显存基线（实测）

基于 **32 GB RAM + NVIDIA 16 GB VRAM（RTX 4060 Ti 16G）** 实测，5 容器全量运行时总显存占用约 **12.6 GB / 16.0 GB**（预留 ~3.4 GB 裕量）：

- `infinity-models`（`Qwen3-Embedding-0.6B` + `bge-reranker-v2-m3`）：~4.2 GB
- `llm-server`（`llama.cpp` + `Qwen3-8B-Q4_K_M.gguf`，8192 上下文）：~8.4 GB

---

## 三、后续可选演进方向

1. **多知识库自动路由**：未来新增非育儿类家庭知识库（如体检报告、家常食谱、家庭装修）时，在 `intent_router` 节点自动识别意图并路由至对应 Qdrant Alias。
2. **多模态问诊输入**：接入本地视觉模型支持皮疹/湿疹照片或化验单图片辅助解读（仅作护理参考并强化就医提示）。
3. **家庭局域网 HTTPS 反向代理**：支持通过 Caddy/Nginx 为手机端提供局域网 HTTPS 访问与 PWA 添加到主屏幕。
