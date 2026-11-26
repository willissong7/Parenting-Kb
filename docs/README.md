# Parenting-KB 文档中心

本目录仅维护 **Parenting-KB** 当前最新形态的权威文档，遵循项目根目录 [AGENTS.md](../AGENTS.md) 规范。

## 1. 产品与界面设计 (`docs/product/`)

- [需求规格说明书 (`requirements.md`)](./product/requirements.md) — 业务目标、核心功能范围与非功能指标
- [功能规划与路线图 (`roadmap.md`)](./product/roadmap.md) — 核心模块规划、显存基线与交付状态
- [双端 UI/UX 设计规范 (`ui_design.md`)](./product/ui_design.md) — `/admin` 暗色控制台与 `/chat` 浅色对话台视觉与交互规范

## 2. 系统架构设计 (`docs/architecture/`)

- [系统总体架构与详细设计 (`system_design.md`)](./architecture/system_design.md) — 完整 5 容器运行机制全景架构图、混合检索与 Qdrant 14 字段 Schema、7 节点 LangGraph 智能体、SQLite 多用户认证与数据隔离设计

## 3. 部署与使用指南 (`docs/guides/`)

- [跨平台部署与运维手册 (`deployment.md`)](./guides/deployment.md) — Windows / WSL2 / Linux 一键部署、离线模型下载与排障指南
- [产品使用与多端 MCP 接入指南 (`user_guide.md`)](./guides/user_guide.md) — `/chat`、`/admin` 使用教程及 Antigravity (`agy`) / Claude Code / Codex / OpenCode / Pi Agent MCP 接入配置
