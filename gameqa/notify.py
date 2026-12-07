"""실패 알림 — 게임별 최신 결과가 실패면 GitHub 이슈를 열고, 다시 통과하면 닫는다.

GitHub Actions 봇이 이슈를 만들면 저장소 주인에게 GitHub 알림(메일·앱)이 간다.
(자기 계정 토큰으로 만든 이슈는 본인에게 알림이 안 가므로 Actions 에서 돌리는 것이 기본)

- 게임마다 열린 이슈는 하나: 실패가 이어지면 새 실패 실행마다 댓글을 단다.
- 이슈 본문 첫 줄의 표식 <!-- gameqa:game=ID last-run=RUN --> 으로 어느 게임·어느 실행까지 알렸는지 기억한다.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

LABEL = "qa-failure"
FAILING = ("fail", "error")
MARKER_RE = re.compile(r"<!-- gameqa:game=(?P<game>[\w.-]+) last-run=(?P<run>[\w.-]+) -->")
STATUS_KO = {"pass": "통과", "warn": "경고", "fail": "실패", "error": "실행 오류", "skip": "건너뜀"}


def latest_runs(index: dict) -> dict[str, dict]:
    """게임별 가장 최근 실행."""
    latest = {}
    for r in index.get("runs", []):
        g = r["game"]
        if g not in latest or r["started"] > latest[g]["started"]:
            latest[g] = r
    return latest


def parse_marker(body: str) -> tuple[str, str] | None:
    m = MARKER_RE.search(body or "")
    return (m["game"], m["run"]) if m else None


def plan(index: dict, open_issues: list[dict]) -> list[dict]:
    """할 일 목록을 만든다 (API 호출 없음 — 테스트하기 쉽게 분리).

    open_issues: [{"number": int, "body": str}] — LABEL 이 붙은 열린 이슈
    돌려주는 항목: {"action": "open"|"comment"|"close", "game": id, "run": 실행, "issue": 번호}
    """
    names = {g["id"]: g.get("name", g["id"]) for g in index.get("games", [])}
    by_game = {}
    for iss in open_issues:
        mk = parse_marker(iss.get("body", ""))
        if mk:
            by_game[mk[0]] = {"number": iss["number"], "last_run": mk[1]}
    actions = []
    for game, run in sorted(latest_runs(index).items()):
        if game not in names:
            continue  # 꺼진 게임
        issue = by_game.get(game)
        failing = run["status"] in FAILING
        if failing and issue is None:
            actions.append({"action": "open", "game": game, "name": names[game], "run": run})
        elif failing and issue["last_run"] != run["id"]:
            actions.append({"action": "comment", "game": game, "name": names[game], "run": run, "issue": issue["number"]})
        elif not failing and issue is not None:
            actions.append({"action": "close", "game": game, "name": names[game], "run": run, "issue": issue["number"]})
    return actions


def site_url(repo: str) -> str:
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}/"


def run_link(repo: str, run: dict) -> str:
    return f"{site_url(repo)}#/run/{run['game']}/{run['id']}"


def describe(repo: str, run: dict, result: dict | None) -> str:
    """실패 실행 요약 (이슈 본문·댓글용)."""
    c = run.get("commit") or {}
    lines = [f"- 결과: **{STATUS_KO.get(run['status'], run['status'])}** · 실행 `{run['id']}` · "
             f"커밋 `{c.get('short') or '?'}` {c.get('message') or ''}".rstrip(),
             f"- 자세히 보기: {run_link(repo, run)}"]
    if result:
        bad = [ch for ch in result.get("checks", []) if ch.get("status") in ("fail", "error")]
        if bad:
            lines.append("")
            lines.append("**실패한 검사**")
            lines += [f"- {ch['name']}: {ch.get('summary', '')}" for ch in bad]
        errs = [i for i in result.get("issues", []) if i.get("severity") == "error"][:5]
        if errs:
            lines.append("")
            lines.append("**오류 (최대 5개)**")
            for i in errs:
                msg = i["message"].splitlines()[0][:200]
                lines.append(f"- `{msg}`" + (f" ×{i['count']}" if i.get("count", 1) > 1 else ""))
    return "\n".join(lines)


def marker(game: str, run_id: str) -> str:
    return f"<!-- gameqa:game={game} last-run={run_id} -->"


# ───────────────────────── GitHub API ─────────────────────────
class GitHub:
    def __init__(self, repo: str, token: str):
        self.repo, self.token = repo, token

    def call(self, method: str, path: str, data: dict | None = None):
        req = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}{path}", method=method,
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "game-qa-notify"})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return json.loads(body) if body else None

    def open_issues(self) -> list[dict]:
        items = self.call("GET", f"/issues?state=open&labels={LABEL}&per_page=100") or []
        return [{"number": i["number"], "body": i.get("body") or ""} for i in items if "pull_request" not in i]

    def body(self, number: int) -> str:
        return (self.call("GET", f"/issues/{number}") or {}).get("body") or ""


def execute(actions: list[dict], repo: str, gh: GitHub | None, load_result) -> list[str]:
    """plan() 결과를 실행. gh 가 None 이면 할 일만 출력(dry run). load_result(game, run_id) -> dict|None"""
    done = []
    for a in actions:
        run, game = a["run"], a["game"]
        text = describe(repo, run, load_result(game, run["id"]))
        if a["action"] == "open":
            title = f"[QA 실패] {a['name']}"
            body = f"{marker(game, run['id'])}\n게임 자동 QA 에서 **{a['name']}** 이(가) 실패했습니다.\n\n{text}\n\n" \
                   f"다시 통과하면 이 이슈는 자동으로 닫힙니다."
            if gh:
                gh.call("POST", "/issues", {"title": title, "body": body, "labels": [LABEL]})
            done.append(f"이슈 열기: {title}")
        elif a["action"] == "comment":
            if gh:
                gh.call("POST", f"/issues/{a['issue']}/comments", {"body": f"또 실패했습니다.\n\n{text}"})
                old = gh.body(a["issue"])
                gh.call("PATCH", f"/issues/{a['issue']}", {"body": MARKER_RE.sub(marker(game, run["id"]), old, count=1)})
            done.append(f"#{a['issue']} 에 댓글: {a['name']} 다시 실패 ({run['id']})")
        elif a["action"] == "close":
            if gh:
                gh.call("POST", f"/issues/{a['issue']}/comments",
                        {"body": f"다시 **{STATUS_KO.get(run['status'], run['status'])}** 했습니다. 이슈를 닫습니다.\n\n"
                                 f"- 실행 `{run['id']}`: {run_link(repo, run)}"})
                gh.call("PATCH", f"/issues/{a['issue']}", {"state": "closed", "state_reason": "completed"})
            done.append(f"#{a['issue']} 닫기: {a['name']} 해결됨 ({run['id']})")
    return done


def token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

