"""실행 결과(result.json) 모델과 index.json 생성."""
from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

from .util import ROOT, fingerprint, now_iso, read_json, sanitize, write_json

RESULTS = ROOT / "results"
SCHEMA = 1
RUNNER_VERSION = "1.0.0"
STATUS_ORDER = {"pass": 0, "skip": 0, "warn": 1, "fail": 2, "error": 3}
MAX_ISSUES = 80
SHOT_MAX_WIDTH = 1280
SHOT_QUALITY = 80


class Check:
    def __init__(self, id: str, name: str, category: str):
        self.data = {"id": id, "name": name, "category": category, "status": "pass",
                     "summary": "", "details": [], "duration_s": 0.0}

    def set(self, status: str, summary: str = "", details: list | None = None, duration: float | None = None):
        self.data["status"] = status
        if summary:
            self.data["summary"] = summary
        if details is not None:
            self.data["details"] = [sanitize(str(d)) for d in details][:200]
        if duration is not None:
            self.data["duration_s"] = round(duration, 1)
        return self


class RunReport:
    """게임 하나의 QA 실행 기록."""

    def __init__(self, game: dict, rid: str):
        self.game = game
        self.dir = RESULTS / game["id"] / rid
        if self.dir.exists():
            shutil.rmtree(self.dir)
        self.dir.mkdir(parents=True)
        self.data = {
            "schema": SCHEMA,
            "id": rid,
            "game": game["id"],
            "game_name": game.get("name", game["id"]),
            "engine": {"type": game["type"], "version": game.get("unity_version", "")},
            "started": now_iso(),
            "finished": None,
            "duration_s": 0,
            "host": host_label(),
            "runner_version": RUNNER_VERSION,
            "commit": {},
            "status": "pass",
            "checks": [],
            "metrics": {},
            "issues": [],
            "screenshots": [],
            "files": [],
            "notes": [],
        }
        self._checks: list[Check] = []
        self._issues: dict[str, dict] = {}

    def check(self, id: str, name: str, category: str) -> Check:
        c = Check(id, name, category)
        self._checks.append(c)
        return c

    def metric(self, key: str, value) -> None:
        if value is not None:
            self.data["metrics"][key] = value

    def note(self, text: str) -> None:
        self.data["notes"].append(sanitize(text))

    def issue(self, source: str, severity: str, message: str, stack: str = "", context: str = "", count: int = 1):
        message = sanitize(message.strip())[:2000]
        fp = fingerprint(source, message)
        if fp in self._issues:
            self._issues[fp]["count"] += count
            return
        if len(self._issues) >= MAX_ISSUES:
            return
        self._issues[fp] = {"id": fp, "source": source, "severity": severity, "message": message,
                            "stack": sanitize(stack.strip())[:4000], "context": sanitize(context)[:300], "count": count}

    def add_file(self, src: Path, name: str | None = None, kind: str = "file") -> str | None:
        src = Path(src)
        if not src.exists():
            return None
        name = name or src.name
        dst = self.dir / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if kind == "screenshot":
            dst = shrink_image(src, dst)
        elif src.resolve() != dst.resolve():
            shutil.copyfile(src, dst)
        rel = dst.relative_to(self.dir).as_posix()
        (self.data["screenshots"] if kind == "screenshot" else self.data["files"]).append(rel)
        return rel

    def add_text(self, name: str, text: str) -> str:
        p = self.dir / name
        p.write_text(sanitize(text), encoding="utf-8")
        rel = p.relative_to(self.dir).as_posix()
        self.data["files"].append(rel)
        return rel

    def finish(self, crashed: str | None = None) -> dict:
        d = self.data
        d["checks"] = [c.data for c in self._checks]
        d["issues"] = sorted(self._issues.values(), key=lambda i: (i["severity"] != "error", -i["count"]))
        worst = "pass"
        for c in d["checks"]:
            if STATUS_ORDER.get(c["status"], 0) > STATUS_ORDER[worst]:
                worst = c["status"]
        if crashed:
            worst = "error"
            d["notes"].append(sanitize("QA 실행기 오류: " + crashed))
        d["status"] = worst
        d["finished"] = now_iso()
        counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "error": 0}
        for c in d["checks"]:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        d["check_counts"] = counts
        d["metrics"].setdefault("errors", sum(i["count"] for i in d["issues"] if i["severity"] == "error"))
        d["metrics"].setdefault("warnings", sum(i["count"] for i in d["issues"] if i["severity"] == "warning"))
        write_json(self.dir / "result.json", d)
        return d


def shrink_image(src: Path, dst: Path) -> Path:
    """스크린샷을 JPG(가로 최대 1280)로 줄여 저장. PNG 는 장당 1MB 가 넘어 저장소가 금방 커진다.
    Pillow 가 없으면(GitHub Actions 등) 그대로 복사한다. 실제로 저장한 경로를 돌려준다."""
    src, dst = Path(src), Path(dst)
    if src.suffix.lower() in (".png", ".bmp"):
        try:
            from PIL import Image
        except ImportError:
            Image = None
        if Image is not None:
            out = dst.with_suffix(".jpg")
            with Image.open(src) as im:
                im = im.convert("RGB")
                if im.width > SHOT_MAX_WIDTH:
                    im = im.resize((SHOT_MAX_WIDTH, round(im.height * SHOT_MAX_WIDTH / im.width)))
                im.save(out, "JPEG", quality=SHOT_QUALITY, optimize=True)
            if src.resolve() == dst.resolve() and out != src:
                src.unlink()
            return out
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)
    return dst


def host_label() -> str:
    if os.environ.get("GITHUB_ACTIONS"):
        return "github-actions"
    if os.environ.get("CLAUDE_CODE_REMOTE") or os.environ.get("CCR_SESSION_ID"):
        return "cloud"
    return f"{platform.system().lower()}-pc"


def build_index(games: list[dict]) -> dict:
    """results/ 아래 모든 result.json을 훑어 사이트가 읽는 요약(index.json)을 만든다."""
    runs = []
    for res in sorted(RESULTS.glob("*/*/result.json")):
        d = read_json(res)
        if not d:
            continue
        runs.append({
            "id": d["id"], "game": d["game"], "status": d["status"], "started": d["started"],
            "duration_s": d.get("duration_s", 0), "host": d.get("host", ""),
            "commit": {k: d.get("commit", {}).get(k) for k in ("sha", "short", "message", "date", "branch")},
            "check_counts": d.get("check_counts", {}),
            "metrics": d.get("metrics", {}),
            "issue_ids": [i["id"] for i in d.get("issues", []) if i["severity"] == "error"],
            "thumb": (d.get("screenshots") or [None])[0],
        })
    runs.sort(key=lambda r: r["started"], reverse=True)
    index = {
        "generated": now_iso(),
        "games": [{k: g.get(k) for k in ("id", "name", "type", "repo", "description", "url", "unity_version")}
                  for g in games if g.get("enabled", True)],
        "runs": runs,
    }
    write_json(RESULTS / "index.json", index)
    return index


def last_commit_tested(game_id: str) -> str | None:
    best = None
    for res in (RESULTS / game_id).glob("*/result.json"):
        d = read_json(res) or {}
        if d.get("status") == "error":
            continue
        if best is None or d["started"] > best["started"]:
            best = d
    return (best or {}).get("commit", {}).get("sha")


def prune(game_id: str, keep: int, keep_shots: int | None = None) -> int:
    """오래된 실행 기록 정리: 게임별 최근 keep개만 남기고,
    그중 최근 keep_shots개 밖의 실행은 스크린샷만 지운다(기록·그래프는 유지)."""
    dirs = sorted([p for p in (RESULTS / game_id).glob("*") if (p / "result.json").exists()], reverse=True)
    removed = 0
    for p in dirs[keep:]:
        shutil.rmtree(p, ignore_errors=True)
        removed += 1
    if keep_shots is not None:
        for p in dirs[keep_shots:keep]:
            drop_screenshots(p)
    return removed


def compact_run(run_dir: Path) -> int:
    """이미 저장된 실행의 PNG 스크린샷을 JPG 로 바꾸고 result.json 경로도 고친다. 줄인 바이트 수를 돌려준다."""
    res = run_dir / "result.json"
    d = read_json(res)
    if not d or not d.get("screenshots"):
        return 0
    saved, shots = 0, []
    for rel in d["screenshots"]:
        p = run_dir / rel
        if p.suffix.lower() == ".png" and p.exists():
            before = p.stat().st_size
            out = shrink_image(p, p)
            if out != p:
                saved += before - out.stat().st_size
                rel = out.relative_to(run_dir).as_posix()
        shots.append(rel)
    if shots != d["screenshots"]:
        d["screenshots"] = shots
        write_json(res, d)
    return saved


def drop_screenshots(run_dir: Path) -> bool:
    """실행 하나의 스크린샷을 지우고 result.json 에서도 뺀다. 지운 게 있으면 True."""
    res = run_dir / "result.json"
    d = read_json(res)
    if not d or not d.get("screenshots"):
        return False
    for rel in d["screenshots"]:
        (run_dir / rel).unlink(missing_ok=True)
    shots = run_dir / "shots"
    if shots.is_dir() and not any(shots.iterdir()):
        shots.rmdir()
    d["notes"] = d.get("notes", []) + [f"오래된 실행이라 스크린샷 {len(d['screenshots'])}장을 정리했습니다."]
    d["screenshots"] = []
    write_json(res, d)
    return True

