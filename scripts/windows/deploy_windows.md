# Windows 平台部署指南（WSL2 + Docker Engine）

本方案为 Windows 平台唯一实测验证的官方部署方式：**Windows 宿主机（NVIDIA 显卡驱动）+ WSL2（Ubuntu-24.04 + Docker Engine + NVIDIA Container Toolkit）**。相比 Docker Desktop 更轻量、内存可控，且已在本机完整验证 5 容器 GPU 直通与局域网访问。

---

## 1. 宿主机前置检查（Windows PowerShell）

1. **确认已安装最新版 NVIDIA Windows 显卡驱动**：
   ```powershell
   nvidia-smi
   ```
   能正常输出显卡型号与显存容量即表示驱动就绪。
2. **确认已安装 Python 3.10+**（用于执行 ModelScope 模型下载脚本）：
   ```powershell
   python --version
   ```
3. **检查或安装 WSL2（Ubuntu-24.04）**：
   ```powershell
   # 查看已安装的 WSL 发行版（确认 VERSION 为 2）
   wsl -l -v

   # 若尚未安装，一键安装 Ubuntu-24.04（按提示设置 Linux 用户名和密码）
   wsl --install -d Ubuntu-24.04
   ```

---

## 2. 进入 WSL2 并配置 Docker + GPU 透传（仅首次）

在 Windows PowerShell 或 CMD 中进入 WSL2：
```powershell
wsl -d Ubuntu-24.04
```

进入 Ubuntu 终端后，执行以下一次性环境准备：
```bash
# ① 严禁在 WSL2 内手动安装 Linux NVIDIA 显卡驱动（WSL2 通过 GPU-PV 自动复用 Windows 驱动）
#    直接验证宿主机 GPU 是否已自动映射进 WSL2：
nvidia-smi

# ② 安装 Docker Engine 与 Docker Compose v2 插件（如尚未安装）
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER

# ③ 安装 nvidia-container-toolkit 并接入 Docker 运行时
#    （按 NVIDIA 官方源安装完成后执行以下两条命令）
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker

# ④ 验证 Docker Compose 可用
docker compose version
```

---

## 3. WSL2 网络与 `.wslconfig` 推荐配置

1. **宿主机 `.wslconfig`**（文件路径：`C:\Users\<你的用户名>\.wslconfig`）：
   ```ini
   [experimental]
   autoMemoryReclaim=gradual
   networkingMode=mirrored
   firewall=true
   hostAddressLoopback=true
   ```
   > 修改 `.wslconfig` 后需在 PowerShell 执行 `wsl --shutdown` 重启 WSL2 生效。
2. **拉取镜像报 `TLS handshake timeout` 避坑**：部分网络环境下 WSL2 `eth0` 默认 `MTU=9000`，在 WSL2 内执行：
   ```bash
   sudo ip link set dev eth0 mtu 1350
   # 并在 /etc/docker/daemon.json 中添加 "mtu": 1350 后重启 Docker
   ```

---

## 4. 一键部署与日常启停

Windows 盘符在 WSL2 中统一挂载在 `/mnt/<小写盘符>/` 下（例如 `E:\Gitee\parenting-kb` 对应 `/mnt/e/Gitee/parenting-kb`）。支持以下两种等价操作方式：

- **方式一：在 Windows 直接双击脚本（自动桥接至 WSL2 `Ubuntu-24.04` 执行）**
  - 首次部署：双击 `scripts\windows\deploy.bat`（或 PowerShell 执行 `powershell -ExecutionPolicy Bypass -File scripts\windows\deploy.ps1`）
  - 日常启动：双击 `scripts\windows\start.bat`
  - 日常停止：双击 `scripts\windows\stop.bat`（`data/` 下的向量库、模型与会话数据均完整保留）
- **方式二：在 WSL2 终端内直接执行**
  ```bash
  cd /mnt/e/Gitee/parenting-kb
  chmod +x scripts/linux/*.sh
  ./scripts/linux/deploy.sh

  # 日常启停
  ./scripts/linux/start.sh
  ./scripts/linux/stop.sh
  ```

部署完成后，在 Windows 浏览器访问：
- 育儿问答台：`http://localhost:8090/`
- 管理控制台：`http://localhost:8088/admin`

---

## 5. 开启家庭局域网访问

如需让同一 Wi-Fi 下的手机或家人电脑访问，在 Windows 上双击运行：
```powershell
scripts\windows\enable_lan_access.bat
```
在弹出的 UAC 窗口点击「是」授权管理员权限，脚本会自动放行 **Windows Defender 防火墙（`Profile=Any`）** 与 **WSL2 Hyper-V 防火墙（`Profiles=Any`）** 的 TCP `8088, 8090` 入站规则（如为 NAT 模式则自动补配 `netsh portproxy`）。

放行后，同局域网设备直接访问：
- 育儿问答台：`http://<本机局域网IP>:8090/`
- 管理控制台：`http://<本机局域网IP>:8088/admin`

---

## 6. 生成干净源码分发包

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\package_release.ps1
```
产物输出至 `dist/parenting-kb-release-<日期>.zip`（不含 `.venv`、模型大文件、向量库与个人聊天数据库）。
