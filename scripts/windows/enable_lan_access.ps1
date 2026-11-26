<#
.SYNOPSIS
    一键放行 Parenting-KB 局域网访问（端口 8088 /admin 与 8090 /chat）
.DESCRIPTION
    自动请求管理员权限，兼容以下三种 Windows 运行环境：
    1. WSL2 Mirrored 模式：放行 Hyper-V 防火墙入站规则（WSL VMCreatorId）
    2. WSL2 NAT 模式：自动配置 netsh portproxy 转发
    3. Windows 防火墙：放行 Private/Domain 局域网 TCP 8088, 8090 入站
#>
param(
    [int[]]$Ports = @(8088, 8090),
    [string]$WslDistro = "Ubuntu-24.04"
)

$ErrorActionPreference = "Stop"

# 若非管理员，自动弹出 UAC 提权执行
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    Write-Host "[INFO] 正在请求管理员权限以配置 Windows / Hyper-V 防火墙..." -ForegroundColor Yellow
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -WslDistro `"$WslDistro`""
    Start-Process powershell -Verb RunAs -ArgumentList $argList
    exit 0
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Parenting-KB 局域网访问一键放行工具 (TCP $($Ports -join ', '))" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. 获取 Windows 局域网 IP
$lanIPs = Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.InterfaceAlias -notmatch "Loopback|WSL|vEthernet|VMware|xray" -and $_.IPAddress -notmatch "^169\.254" } |
    Select-Object -ExpandProperty IPAddress
$primaryIP = ($lanIPs | Select-Object -First 1)
Write-Host "[1/4] 检测到本机局域网 IP: $($lanIPs -join ', ')" -ForegroundColor Green

# 2. 放行 Windows Defender 防火墙入站（Any：同时兼容家庭 Wi-Fi 处于 Public / Private）
Write-Host "[2/4] 配置 Windows 防火墙入站放行规则 (Profile=Any)..." -ForegroundColor Yellow
$ruleName = "Parenting-KB LAN Access (8088, 8090)"
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $ruleName `
    -Direction Inbound -Action Allow -Protocol TCP `
    -LocalPort $Ports -Profile Any | Out-Null
Write-Host "[ OK ] Windows 防火墙入站规则已生效 (Profile=Any)。" -ForegroundColor Green

# 3. 放行 WSL2 Mirrored 模式 Hyper-V 防火墙（若存在该 Cmdlet）
Write-Host "[3/4] 配置 WSL2 Hyper-V 防火墙规则（适配 Mirrored 网络模式）..." -ForegroundColor Yellow
$wslCreatorId = "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}"
if (Get-Command New-NetFirewallHyperVRule -ErrorAction SilentlyContinue) {
    $hvRuleName = "ParentingKB-WSL2-LAN-Inbound"
    Get-NetFirewallHyperVRule -Name $hvRuleName -ErrorAction SilentlyContinue | Remove-NetFirewallHyperVRule -ErrorAction SilentlyContinue
    New-NetFirewallHyperVRule -Name $hvRuleName `
        -DisplayName $ruleName `
        -VMCreatorId $wslCreatorId `
        -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPorts ($Ports | ForEach-Object { "$_" }) `
        -Profiles Any | Out-Null
    Write-Host "[ OK ] Hyper-V 防火墙 WSL2 入站规则已生效 (Profiles=Any)。" -ForegroundColor Green
} else {
    Write-Host "[SKIP] 当前 Windows 版本无 Hyper-V 防火墙 Cmdlet，跳过。" -ForegroundColor DarkGray
}

# 4. 检测 WSL2 是否处于 NAT 模式（若 WSL IP 不含本机局域网 IP，则自动补配 portproxy）
Write-Host "[4/4] 检测 WSL2 网络模式..." -ForegroundColor Yellow
try {
    $wslIpsRaw = (wsl -d $WslDistro -u root -- hostname -I 2>$null)
    $wslIps = ($wslIpsRaw -split "\s+") | Where-Object { $_ -match "^\d+\.\d+\.\d+\.\d+$" }
    if ($primaryIP -and ($wslIps -contains $primaryIP)) {
        Write-Host "[ OK ] 检测到 WSL2 Mirrored 镜像网络模式，无需额外 portproxy 转发。" -ForegroundColor Green
    } elseif ($wslIps.Count -gt 0) {
        $wslNatIp = $wslIps[0]
        Write-Host "[INFO] 检测到 WSL2 NAT 模式 ($wslNatIp)，正在配置 portproxy 转发..." -ForegroundColor Cyan
        foreach ($p in $Ports) {
            netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=$p 2>$null | Out-Null
            netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=$p connectaddress=$wslNatIp connectport=$p | Out-Null
        }
        Write-Host "[ OK ] 已将 0.0.0.0:($($Ports -join ',')) 转发至 WSL2 ($wslNatIp)。" -ForegroundColor Green
    }
} catch {
    Write-Host "[SKIP] 未检测到运行中的 WSL2 ($WslDistro)，如使用 Docker Desktop 原生端口映射则已就绪。" -ForegroundColor DarkGray
}

# 5. 自检局域网 IP 连通性
Write-Host "`n============================================================" -ForegroundColor Green
if ($primaryIP) {
    foreach ($p in $Ports) {
        try {
            $res = Invoke-RestMethod -Uri "http://${primaryIP}:${p}/health" -TimeoutSec 4
            Write-Host "  [PASS] http://${primaryIP}:${p}/health -> $($res.status)" -ForegroundColor Green
        } catch {
            Write-Host "  [WARN] http://${primaryIP}:${p}/health 暂未响应（请确认容器已启动且未开启 VPN 接管局域网流量）" -ForegroundColor Yellow
        }
    }
    Write-Host ""
    Write-Host "  手机 / 家人电脑请访问：" -ForegroundColor Cyan
    Write-Host "    育儿问答台 (/chat) : http://${primaryIP}:8090/" -ForegroundColor White
    Write-Host "    管理控制台 (/admin): http://${primaryIP}:8088/admin" -ForegroundColor White
}
Write-Host "============================================================" -ForegroundColor Green
Pause
