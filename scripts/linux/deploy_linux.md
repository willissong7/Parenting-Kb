# Linux 平台部署指南

> **验证状态说明**：本部署流程与 `scripts/linux/*.sh` 目前仅在 **WSL2 (`Ubuntu-24.04`)** 环境中完成端到端实测，**原生纯 Linux 物理机/服务器尚未实际验证**；若在原生 Linux 部署遇到 NVIDIA 驱动、Docker 权限或防火墙差异，请结合对应发行版微调。

适用于原生 **Linux（Ubuntu / Debian / CentOS 等）** 服务器或台式机。

---

## 1. 前置条件

- 已安装 **Docker Engine** 与 **Docker Compose v2** 插件（`docker compose version` 正常输出）；
- 已安装 **NVIDIA 驱动** 与 **`nvidia-container-toolkit`**，确保容器可调用 GPU：
  ```bash
  nvidia-smi
  docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi
  ```
- 系统已安装 **Python 3.10+**（用于运行 ModelScope 模型下载脚本）。

---

## 2. 一键部署

在项目根目录执行：
```bash
chmod +x scripts/linux/*.sh
./scripts/linux/deploy.sh

# 如已提前在 data/models/ 准备好模型，可跳过下载：
./scripts/linux/deploy.sh --skip-models
```

脚本会自动完成：Docker/GPU 检测 → 生成 `.env` → 调用 `scripts/common/download_models.py` 拉取 3 个本地模型 → 加速拉取 `llama.cpp` CUDA 镜像（内置 `ghcr.nju.edu.cn` 回退）→ `docker compose up -d --build` → 探活等待服务就绪。

---

## 3. 日常启停与局域网放行

```bash
# 启动全部容器
./scripts/linux/start.sh

# 停止全部容器（data/ 数据与模型完整保留）
./scripts/linux/stop.sh
```

容器默认监听 `0.0.0.0:8088` 与 `0.0.0.0:8090`。若宿主机开启了防火墙，放行这两个 TCP 端口即可供局域网设备访问：
```bash
# Ubuntu / Debian (ufw)
sudo ufw allow 8088/tcp
sudo ufw allow 8090/tcp

# RHEL / CentOS / Rocky (firewalld)
sudo firewall-cmd --permanent --add-port=8088/tcp --add-port=8090/tcp
sudo firewall-cmd --reload
```
