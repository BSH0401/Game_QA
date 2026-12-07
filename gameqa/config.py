"""games.json(공용) + config.local.json(이 PC 전용) 읽기."""
from __future__ import annotations

import copy
from pathlib import Path

from .util import ROOT, read_json

DEFAULTS = {
    "smoke_seconds": 45,        # 씬마다 플레이 모드로 돌려 보는 시간(초)
    "screenshots": 3,           # 씬마다 남길 스크린샷 수
    "build": False,             # 플레이어 빌드까지 확인할지 (--build 로도 켤 수 있음)
    "tests": True,              # Unity Test Framework 테스트가 있으면 실행
    "keep_runs": 60,            # 게임별로 남길 실행 기록 수
    "keep_shots": 10,           # 그중 스크린샷까지 남길 최근 실행 수 (저장소 용량 절약)
    "import_timeout_min": 90,   # 첫 임포트(Library 생성) 제한 시간
    "step_timeout_min": 20,     # 그 밖의 Unity 실행 한 번의 제한 시간
    "monkey_actions": 80,       # 웹게임 무작위 클릭 횟수
}


def load() -> dict:
    cfg = read_json(ROOT / "games.json")
    if cfg is None:
        raise SystemExit("games.json 을 읽을 수 없습니다.")
    local = read_json(ROOT / "config.local.json", {}) or {}
    defaults = {**DEFAULTS, **cfg.get("defaults", {}), **local.get("defaults", {})}
    overrides = local.get("games", {})
    games = []
    for g in cfg["games"]:
        g = {**defaults, **copy.deepcopy(g), **overrides.get(g["id"], {})}
        g.setdefault("name", g["id"])
        g.setdefault("enabled", True)
        g.setdefault("project_path", "")
        g.setdefault("smoke_args", [])
        games.append(g)
    return {
        "owner": cfg.get("owner", ""),
        "games": games,
        "local": local,
        "workspace": Path(local.get("workspace") or ROOT / "workspace"),
    }


def select(cfg: dict, names: list[str]) -> list[dict]:
    games = [g for g in cfg["games"] if g["enabled"]]
    if not names or names == ["all"]:
        return games
    picked = []
    for n in names:
        key = n.lower().replace("-", "_")
        match = [g for g in cfg["games"] if key in (g["id"], g["repo"].split("/")[-1].lower().replace("-", "_"))]
        if not match:
            raise SystemExit(f"'{n}' 게임을 games.json 에서 찾지 못했습니다. 목록: "
                             + ", ".join(g["id"] for g in cfg["games"]))
        picked += match
    return picked
