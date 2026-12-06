"""게임 저장소를 QA 전용 작업 폴더(workspace/)에 받아 오기.

사용자가 평소 작업하는 폴더는 건드리지 않는다. 기본 브랜치(또는 games.json 의 branch)의
최신 커밋을 받아서 그 커밋을 검사하고, 결과에 커밋 정보를 남긴다.
"""
from __future__ import annotations

import os
from pathlib import Path

from .util import log, run


def _url(repo: str) -> str:
    token = os.environ.get("QA_GH_TOKEN") or (os.environ.get("GITHUB_TOKEN") if os.environ.get("GITHUB_ACTIONS") else None)
    if token:
        return f"https://x-access-token:{token}@github.com/{repo}.git"
    return f"https://github.com/{repo}.git"


def _git(args: list[str], cwd: Path | None = None, timeout: float = 1800) -> tuple[int, str]:
    code, out, _ = run(["git", "-c", "core.longpaths=true", *args], cwd=cwd, timeout=timeout)
    return code, out


def sync(game: dict, workspace: Path, fetch: bool = True) -> tuple[Path, dict]:
    """작업 폴더를 최신 커밋으로 맞추고 (저장소 경로, 커밋 정보)를 돌려준다."""
    if game.get("local_path"):
        path = Path(game["local_path"]).expanduser()
        if not path.exists():
            raise RuntimeError(f"local_path 가 없습니다: {path}")
        info = commit_info(path)
        info["local"] = True
        return path, info

    path = workspace / game["id"]
    branch = game.get("branch")
    if not (path / ".git").exists():
        log(f"저장소 받는 중: {game['repo']} (처음 한 번은 오래 걸릴 수 있음)")
        path.parent.mkdir(parents=True, exist_ok=True)
        args = ["clone", "--depth", "1"]
        if branch:
            args += ["--branch", branch]
        code, out = _git(args + [_url(game["repo"]), str(path)], timeout=3600)
        if code != 0:
            raise RuntimeError("git clone 실패: " + out[-800:].replace(os.environ.get("QA_GH_TOKEN", "\0"), "***"))
    elif fetch:
        if not branch:
            _, branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path)
            branch = branch.strip()
        _git(["remote", "set-url", "origin", _url(game["repo"])], cwd=path)
        code, out = _git(["fetch", "--depth", "1", "origin", branch], cwd=path, timeout=3600)
        if code != 0:
            raise RuntimeError("git fetch 실패: " + out[-800:])
        _git(["reset", "--hard", "FETCH_HEAD"], cwd=path)
    # 지난 실행이 남긴 파일 정리 (Library 등 .gitignore 대상은 남겨서 임포트 캐시로 재사용)
    _git(["clean", "-fdq"], cwd=path)
    _git(["remote", "set-url", "origin", f"https://github.com/{game['repo']}.git"], cwd=path)
    return path, commit_info(path)


def commit_info(path: Path) -> dict:
    code, out = _git(["log", "-1", "--format=%H%x1f%h%x1f%s%x1f%cI%x1f%an"], cwd=path)
    if code != 0:
        return {}
    sha, short, subject, date, author = (out.strip().split("\x1f") + [""] * 5)[:5]
    _, branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path)
    _, dirty = _git(["status", "--porcelain"], cwd=path)
    return {"sha": sha, "short": short, "message": subject, "date": date, "author": author,
            "branch": branch.strip(), "dirty": bool(dirty.strip())}


def tracked_files(path: Path) -> list[str]:
    code, out = _git(["ls-files", "-z"], cwd=path)
    if code != 0:
        return [str(p.relative_to(path)).replace("\\", "/") for p in path.rglob("*") if p.is_file() and ".git" not in p.parts]
    return [f for f in out.split("\0") if f]
