"""Hardware telemetry sampler for CPU, RAM, and NVIDIA GPU metrics."""

import asyncio
from collections import deque
import subprocess
import psutil

from kb_common.models import SystemTelemetry


def _query_nvidia_smi() -> dict[str, object] | None:
    """Query GPU metrics via nvidia-smi without allocating CUDA memory."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
        if not out:
            return None
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        if len(parts) < 6:
            return None
        return {
            "gpu_name": parts[0],
            "vram_used_gb": round(float(parts[1]) / 1024.0, 2),
            "vram_total_gb": round(float(parts[2]) / 1024.0, 2),
            "gpu_util": float(parts[3]),
            "gpu_temp": int(float(parts[4])),
            "gpu_power": round(float(parts[5]), 1) if parts[5] not in ("[N/A]", "N/A") else 0.0,
        }
    except Exception:
        return None


class TelemetrySampler:
    """Samples host/container CPU, RAM, and GPU stats into a 60s ring buffer."""

    def __init__(self, max_points: int = 30) -> None:
        self._cpu_hist: deque[float] = deque(maxlen=max_points)
        self._ram_hist: deque[float] = deque(maxlen=max_points)
        self._vram_hist: deque[float] = deque(maxlen=max_points)
        self._gpu_util_hist: deque[float] = deque(maxlen=max_points)
        self._latest = SystemTelemetry(cpu_cores=psutil.cpu_count() or 1)
        self._task: asyncio.Task[None] | None = None

    def sample_once(self) -> SystemTelemetry:
        """Collect one snapshot of CPU, RAM, and GPU metrics."""
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        mem = psutil.virtual_memory()
        ram_used = round(mem.used / (1024**3), 2)
        ram_total = round(mem.total / (1024**3), 2)
        ram_pct = round(mem.percent, 1)

        gpu = _query_nvidia_smi()
        if gpu:
            vram_used = float(gpu["vram_used_gb"])
            vram_total = float(gpu["vram_total_gb"])
            gpu_util = float(gpu["gpu_util"])
            gpu_name = str(gpu["gpu_name"])
            gpu_temp = int(gpu["gpu_temp"])
            gpu_power = float(gpu["gpu_power"])
            gpu_ok = True
        else:
            vram_used = 0.0
            vram_total = 0.0
            gpu_util = 0.0
            gpu_name = "Unavailable"
            gpu_temp = 0
            gpu_power = 0.0
            gpu_ok = False

        self._cpu_hist.append(cpu_pct)
        self._ram_hist.append(ram_used)
        self._vram_hist.append(vram_used)
        self._gpu_util_hist.append(gpu_util)

        self._latest = SystemTelemetry(
            cpu_percent=cpu_pct,
            cpu_cores=psutil.cpu_count() or 1,
            ram_used_gb=ram_used,
            ram_total_gb=ram_total,
            ram_percent=ram_pct,
            gpu_available=gpu_ok,
            gpu_name=gpu_name,
            gpu_vram_used_gb=vram_used,
            gpu_vram_total_gb=vram_total,
            gpu_util_percent=gpu_util,
            gpu_temp_c=gpu_temp,
            gpu_power_w=gpu_power,
            history_cpu=list(self._cpu_hist),
            history_ram=list(self._ram_hist),
            history_vram=list(self._vram_hist),
            history_gpu_util=list(self._gpu_util_hist),
        )
        return self._latest

    def get_latest(self) -> SystemTelemetry:
        """Return latest sampled telemetry snapshot."""
        if not self._cpu_hist:
            return self.sample_once()
        return self._latest

    def start(self, interval_seconds: float = 2.0) -> None:
        """Start background sampling loop."""
        psutil.cpu_percent(interval=None)
        self.sample_once()

        async def _loop() -> None:
            while True:
                await asyncio.sleep(interval_seconds)
                await asyncio.to_thread(self.sample_once)

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        """Cancel background sampling loop."""
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
