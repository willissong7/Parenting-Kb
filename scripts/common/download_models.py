#!/usr/bin/env python3
"""Cross-platform offline model downloader for Parenting-KB via ModelScope.

Downloads all 3 required local models into ./data/models/ grouped by capability -> vendor:
  1. Qwen/Qwen3-Embedding-0.6B  -> data/models/embedding/Qwen/Qwen3-Embedding-0.6B
  2. BAAI/bge-reranker-v2-m3    -> data/models/reranking/BAAI/bge-reranker-v2-m3
  3. Qwen3-8B-Q4_K_M.gguf       -> data/models/llm/Qwen/Qwen3-8B-Q4_K_M.gguf

Idempotent: skips any model already present on disk.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "data" / "models"

EMBEDDING_REPO = "Qwen/Qwen3-Embedding-0.6B"
RERANKER_REPO = "BAAI/bge-reranker-v2-m3"
LLM_REPO = "Qwen/Qwen3-8B-GGUF"
LLM_FILENAME = "Qwen3-8B-Q4_K_M.gguf"


def ensure_modelscope() -> None:
    """Import modelscope or install it cleanly into the active Python environment."""
    try:
        import modelscope  # noqa: F401
        return
    except ImportError:
        print("[INFO] 正在安装 modelscope 下载器（国内高速镜像）...")
        subprocess.check_call(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--quiet",
                "-i",
                "https://pypi.tuna.tsinghua.edu.cn/simple",
                "modelscope",
            ]
        )


def download_hf_dir(repo_id: str, target_dir: Path) -> None:
    """Download a full model repository directly into target_dir."""
    if target_dir.exists() and (target_dir / "config.json").exists():
        print(f"[SKIP] 已存在模型目录: {target_dir}")
        return
    from modelscope import snapshot_download

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    print(f"[DOWN] 正在从 ModelScope 拉取 {repo_id} -> {target_dir} ...")
    snapshot_download(model_id=repo_id, local_dir=str(target_dir))
    print(f"[ OK ] 完成: {target_dir}")


def download_gguf(repo_id: str, filename: str, target_file: Path) -> None:
    """Download a single GGUF file into data/models/llm/."""
    if target_file.exists() and target_file.stat().st_size > 1_000_000_000:
        size_gb = target_file.stat().st_size / (1024**3)
        print(f"[SKIP] 已存在量化大模型: {target_file} ({size_gb:.2f} GB)")
        return
    from modelscope import snapshot_download

    target_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = MODELS_DIR / "_tmp_llm"
    print(f"[DOWN] 正在从 ModelScope 拉取 {repo_id}/{filename} (~5.0 GB)...")
    snapshot_download(
        model_id=repo_id,
        allow_patterns=[filename],
        local_dir=str(tmp_dir),
    )
    downloaded = tmp_dir / filename
    if not downloaded.exists():
        matches = list(tmp_dir.rglob(filename))
        if not matches:
            raise FileNotFoundError(f"下载完成但未找到目标文件: {filename}")
        downloaded = matches[0]
    shutil.move(str(downloaded), str(target_file))
    shutil.rmtree(tmp_dir, ignore_errors=True)
    size_gb = target_file.stat().st_size / (1024**3)
    print(f"[ OK ] 完成: {target_file} ({size_gb:.2f} GB)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Download Parenting-KB local models via ModelScope")
    parser.add_argument("--skip-llm", action="store_true", help="Skip Qwen3-8B-Q4_K_M.gguf download")
    parser.add_argument("--skip-infinity", action="store_true", help="Skip Embedding & Reranker download")
    args = parser.parse_args()

    ensure_modelscope()
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    if not args.skip_infinity:
        download_hf_dir(EMBEDDING_REPO, MODELS_DIR / "embedding" / "Qwen" / "Qwen3-Embedding-0.6B")
        download_hf_dir(RERANKER_REPO, MODELS_DIR / "reranking" / "BAAI" / "bge-reranker-v2-m3")

    if not args.skip_llm:
        download_gguf(LLM_REPO, LLM_FILENAME, MODELS_DIR / "llm" / "Qwen" / LLM_FILENAME)

    print("\n[DONE] 全部本地模型准备就绪！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
