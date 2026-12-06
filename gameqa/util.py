"""공통 도우미: 로그 출력, 프로세스 실행, 경로 정리."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = sys.platform.startswith("win")


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def run_id() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


_color = sys.stdout.isatty() and not IS_WINDOWS or os.environ.get("WT_SESSION")


def log(msg: str, level: str = "info") -> None:
    colors = {"info": "", "ok": "\033[32m", "warn": "\033[33m", "fail": "\033[31m", "step": "\033[36m"}
    prefix = {"info": "  ", "ok": "✔ ", "warn": "! ", "fail": "✘ ", "step": "▶ "}[level]
    line = f"{prefix}{msg}"
    if _color and colors[level]:
        line = f"{colors[level]}{line}\033[0m"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:  # 오래된 Windows 콘솔
        print(line.encode("ascii", "replace").decode(), flush=True)


def run(cmd: list[str], cwd: Path | None = None, timeout: float | None = None,
        env: dict | None = None, check: bool = False) -> tuple[int, str, float]:
    """명령 실행. (종료코드, 합친 출력, 걸린 초). 시간 초과면 종료코드 -9."""
    start = time.time()
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    try:
        p = subprocess.run(cmd, cwd=cwd, env=full_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, text=True, encoding="utf-8", errors="replace")
        code, out = p.returncode, p.stdout or ""
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        code = -9
    except FileNotFoundError as e:
        code, out = -1, str(e)
    if check and code != 0:
        raise RuntimeError(f"명령 실패({code}): {' '.join(cmd)}\n{out[-2000:]}")
    return code, out, time.time() - start


_HOME = str(Path.home())


def sanitize(text: str) -> str:
    """공개 사이트에 올라가도 되도록 로컬 사용자 경로와 토큰을 가린다."""
    if not text:
        return text
    for home in {_HOME, _HOME.replace("\\", "/")}:
        if len(home) > 3:
            text = text.replace(home, "~")
    text = re.sub(r"(?i)([A-Z]:[\\/]Users[\\/])[^\\/\s]+", r"\1~", text)
    text = re.sub(r"/home/[^/\s]+", "/home/~", text)
    text = re.sub(r"(x-access-token:|ghp_|github_pat_)[A-Za-z0-9_]+", r"\1***", text)
    return text


def fingerprint(source: str, message: str) -> str:
    """같은 문제를 실행 사이에 비교하기 위한 지문(숫자·주소는 무시)."""
    norm = re.sub(r"0x[0-9a-fA-F]+|\d+", "#", message.strip().splitlines()[0] if message.strip() else "")
    return hashlib.sha1(f"{source}|{norm}".encode("utf-8")).hexdigest()[:12]


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def tail_lines(text: str, n: int) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-n:])


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"
