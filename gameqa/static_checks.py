"""Unity 없이도 돌릴 수 있는 정적 검사 (클라우드·GitHub Actions 에서도 동작)."""
from __future__ import annotations

import re
import time
from collections import defaultdict
from pathlib import Path

from .report import RunReport
from .repo import tracked_files
from .util import human_size

GUID_RE = re.compile(r"^guid:\s*([0-9a-f]{32})", re.M)
TODO_RE = re.compile(r"//.*\b(TODO|FIXME|HACK|XXX)\b")
EMPTY_CATCH_RE = re.compile(r"catch(\s*\([^)]*\))?\s*\{\s*\}")
DEPRECATED_RE = re.compile(r"\b(FindObjectOfType|FindObjectsOfType)\s*[<(]")


def unity_project_root(repo_path: Path, game: dict) -> Path:
    return repo_path / game["project_path"] if game.get("project_path") else repo_path


def run_unity_static(rep: RunReport, repo_path: Path, game: dict) -> None:
    proj = unity_project_root(repo_path, game)
    prefix = (game["project_path"].strip("/") + "/") if game.get("project_path") else ""
    files = [f[len(prefix):] for f in tracked_files(repo_path) if f.startswith(prefix)]
    fileset = set(files)

    # 1) 프로젝트 구조 ------------------------------------------------------
    t = time.time()
    c = rep.check("static.project", "프로젝트 구조", "static")
    problems = []
    if not (proj / "ProjectSettings" / "ProjectVersion.txt").exists():
        problems.append("ProjectSettings/ProjectVersion.txt 없음 — Unity 프로젝트 경로를 확인하세요")
    for d in ("Library/", "Temp/", "Logs/", "obj/"):
        n = sum(1 for f in files if f.startswith(d))
        if n:
            problems.append(f"{d} 폴더가 저장소에 커밋되어 있음 ({n}개 파일) — .gitignore 확인")
    recovery = [f for f in files if f.startswith("Assets/_Recovery/")]
    if recovery:
        problems.append(f"Unity 비정상 종료 복구 씬(Assets/_Recovery)이 커밋되어 있음: {', '.join(recovery[:3])}")
    scenes = build_scenes(proj)
    missing_scenes = [s for s in scenes if s not in fileset and not (proj / s).exists()]
    for s in missing_scenes:
        problems.append(f"Build Settings 에 등록된 씬이 없음: {s}")
    c.set("warn" if problems else "pass",
          f"빌드 씬 {len(scenes)}개" + (f", 문제 {len(problems)}건" if problems else ", 이상 없음"),
          problems + [f"빌드 씬: {s}" for s in scenes], time.time() - t)

    # 2) .meta 짝 맞추기 + GUID 중복 ------------------------------------------
    t = time.time()
    c = rep.check("static.meta", ".meta 파일 / GUID", "static")
    asset_files = [f for f in files if f.startswith("Assets/") and not f.endswith(".meta")]
    asset_dirs = set()
    for f in asset_files + [f for f in files if f.startswith("Assets/") and f.endswith(".meta")]:
        parts = f.split("/")[:-1]
        for i in range(2, len(parts) + 1):  # 모든 상위 폴더 (Assets 자체 제외)
            asset_dirs.add("/".join(parts[:i]))
    missing_meta = [f for f in asset_files if f + ".meta" not in fileset and not _ignored_name(f)]
    missing_dir_meta = sorted(d for d in asset_dirs if d + ".meta" not in fileset and not _ignored_name(d))
    orphan = [f for f in files if f.startswith("Assets/") and f.endswith(".meta")
              and f[:-5] not in fileset and f[:-5] not in asset_dirs and not _ignored_name(f[:-5])]
    guids: dict[str, list[str]] = defaultdict(list)
    for f in files:
        if f.endswith(".meta"):
            try:
                m = GUID_RE.search((proj / f).read_text(encoding="utf-8", errors="replace")[:600])
            except OSError:
                continue
            if m:
                guids[m.group(1)].append(f)
    dups = {g: fs for g, fs in guids.items() if len(fs) > 1}
    details = ([f"GUID 중복 {g}: {', '.join(fs)}" for g, fs in dups.items()]
               + [f".meta 없음: {f}" for f in missing_meta[:60]]
               + [f"폴더 .meta 없음: {d}" for d in missing_dir_meta[:30]]
               + [f"짝 없는 .meta: {f}" for f in orphan[:60]])
    status = "fail" if dups else ("warn" if (missing_meta or orphan or missing_dir_meta) else "pass")
    c.set(status, f"에셋 {len(asset_files)}개 · .meta 없음 {len(missing_meta) + len(missing_dir_meta)} · "
                  f"짝 없는 .meta {len(orphan)} · GUID 중복 {len(dups)}", details, time.time() - t)
    for g, fs in dups.items():
        rep.issue("static", "error", f"GUID 중복: {g}", "\n".join(fs))
    rep.metric("assets", len(asset_files))

    # 3) C# 코드 ------------------------------------------------------------
    t = time.time()
    c = rep.check("static.code", "C# 코드 점검", "static")
    cs = [f for f in files if f.endswith(".cs") and f.startswith("Assets/")]
    loc = 0
    todos, empty_catch, deprecated = [], [], []
    for f in cs:
        try:
            text = (proj / f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        loc += sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("//"))
        for i, ln in enumerate(lines, 1):
            if TODO_RE.search(ln):
                todos.append(f"{f}:{i}  {ln.strip()[:140]}")
            if DEPRECATED_RE.search(ln):
                deprecated.append(f"{f}:{i}  {ln.strip()[:140]}")
        for m in EMPTY_CATCH_RE.finditer(text):
            empty_catch.append(f"{f}:{text.count(chr(10), 0, m.start()) + 1}  빈 catch 블록 (예외를 조용히 삼킴)")
    rep.metric("cs_files", len(cs))
    rep.metric("loc", loc)
    rep.metric("todos", len(todos))
    details = empty_catch[:40] + deprecated[:40] + todos[:80]
    summary = f"스크립트 {len(cs)}개 · {loc:,}줄 · TODO {len(todos)} · 빈 catch {len(empty_catch)} · 구식 API {len(deprecated)}"
    c.set("warn" if empty_catch else "pass", summary, details, time.time() - t)

    # 4) 큰 파일 ------------------------------------------------------------
    run_large_files(rep, repo_path)


def run_large_files(rep: RunReport, repo_path: Path) -> None:
    t = time.time()
    c = rep.check("static.size", "큰 파일 / 저장소 용량", "static")
    total = 0
    big = []
    for f in tracked_files(repo_path):
        try:
            size = (repo_path / f).stat().st_size
        except OSError:
            continue
        total += size
        if size > 50 * 1024 * 1024:
            big.append((size, f))
    big.sort(reverse=True)
    over = [f for s, f in big if s > 100 * 1024 * 1024]
    rep.metric("repo_bytes", total)
    c.set("fail" if over else ("warn" if big else "pass"),
          f"추적 파일 합계 {human_size(total)}" + (f" · 50MB 넘는 파일 {len(big)}개" if big else ""),
          [f"{human_size(s)}  {f}" + ("  ← GitHub 100MB 제한 초과" if s > 100 * 1024 * 1024 else "") for s, f in big],
          time.time() - t)


def build_scenes(proj: Path) -> list[str]:
    p = proj / "ProjectSettings" / "EditorBuildSettings.asset"
    if not p.exists():
        return []
    text = p.read_text(encoding="utf-8", errors="replace")
    scenes = []
    for block in re.split(r"\n\s*- enabled:", text)[1:]:
        enabled = block.strip().startswith("1")
        m = re.search(r"path:\s*(.+)", block)
        if enabled and m and m.group(1).strip():
            scenes.append(m.group(1).strip())
    return scenes


def _ignored_name(path: str) -> bool:
    # Unity 가 무시하는 이름: 숨김(.), ~로 끝남, cvs, *.tmp
    for part in path.split("/"):
        if part.startswith(".") or part.endswith("~") or part.lower() == "cvs" or part.endswith(".tmp"):
            return True
    return False

