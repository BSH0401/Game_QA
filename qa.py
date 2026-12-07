#!/usr/bin/env python3
"""게임 자동 QA 실행기.

  python qa.py run                 모든 게임 검사
  python qa.py run gear_potion     특정 게임만
  python qa.py run --changed-only  지난 검사 이후 새 커밋이 있는 게임만
  python qa.py run --build         플레이어 빌드까지 확인
  python qa.py run --publish       검사 후 결과를 GitHub 에 올려 사이트에 반영
  python qa.py serve               기록 사이트를 이 PC 에서 바로 보기 (http://localhost:8765)
  python qa.py list                게임 목록과 최근 결과
  python qa.py doctor              Unity·Git·Playwright 설치 상태 점검
  python qa.py schedule --time 03:30   (Windows) 매일 자동 실행 등록 / --remove 해제
"""
from __future__ import annotations

import argparse
import http.server
import os
import re
import shutil
import sys
import time
import traceback
import webbrowser
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("Python 3.9 이상이 필요합니다.")
try:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
except Exception:
    pass

from gameqa import config, perf, report, repo
from gameqa.util import IS_WINDOWS, ROOT, human_size, log, run, run_id

STATUS_KO = {"pass": "통과", "warn": "경고", "fail": "실패", "error": "실행 오류", "skip": "건너뜀"}


def cmd_run(args) -> int:
    cfg = config.load()
    games = config.select(cfg, args.games)
    if args.type:
        games = [g for g in games if g["type"] == args.type]
    rid = run_id()
    summary = []
    for g in games:
        log(f"[{g['name']}] QA 시작 ({g['repo']})", "step")
        t0 = time.time()
        rep = None
        try:
            path, commit = repo.sync(g, cfg["workspace"], fetch=not args.no_fetch)
            if args.changed_only and not commit.get("dirty") and commit.get("sha") == report.last_commit_tested(g["id"]):
                log(f"새 커밋 없음 ({commit.get('short')}) — 건너뜀")
                summary.append((g, None))
                continue
            rep = report.RunReport(g, rid)
            rep.data["commit"] = commit
            log(f"커밋 {commit.get('short')} {commit.get('message', '')[:60]}")
            if g["type"] == "unity":
                from gameqa import static_checks, unity
                static_checks.run_unity_static(rep, path, g)
                if not args.static_only:
                    unity.run_unity(rep, path, g, cfg, args)
            elif g["type"] == "web":
                from gameqa import web
                web.run_web_static(rep, path, g)
                if not args.static_only:
                    web.run_web_browser(rep, path, g, cfg, args)
            else:
                raise RuntimeError(f"알 수 없는 type: {g['type']}")
            perf.run_perf_check(rep)
            rep.data["duration_s"] = round(time.time() - t0)
            d = rep.finish()
        except KeyboardInterrupt:
            if rep:
                rep.data["duration_s"] = round(time.time() - t0)
                rep.finish("사용자가 중단함")
            raise
        except Exception as e:  # 한 게임이 실패해도 다음 게임은 계속
            traceback.print_exc()
            if rep is None:
                rep = report.RunReport(g, rid)
            rep.data["duration_s"] = round(time.time() - t0)
            d = rep.finish(f"{type(e).__name__}: {e}")
        level = {"pass": "ok", "warn": "warn"}.get(d["status"], "fail")
        log(f"[{g['name']}] {STATUS_KO[d['status']]} — 오류 {d['metrics'].get('errors', 0)}건, "
            f"{d['duration_s']}초  → results/{g['id']}/{rid}/", level)
        summary.append((g, d))
        removed = report.prune(g["id"], g["keep_runs"], g["keep_shots"])
        if removed:
            log(f"오래된 기록 {removed}개 정리")

    report.build_index(cfg["games"])
    print()
    log("요약", "step")
    for g, d in summary:
        print(f"  {g['name']:<20} {'(변경 없음)' if d is None else STATUS_KO[d['status']]}")
    if args.publish:
        cmd_publish(args)
    failed = any(d and d["status"] in ("fail", "error") for _, d in summary)
    return 1 if failed else 0


def cmd_publish(args) -> int:
    log("결과를 GitHub 에 올리는 중…", "step")
    run(["git", "add", "results"], cwd=ROOT)
    code, out, _ = run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
    if code == 0:
        log("올릴 새 결과가 없습니다.")
        return 0
    run(["git", "commit", "-m", f"QA 결과 {run_id()}"], cwd=ROOT, check=True)
    for attempt in range(3):
        run(["git", "pull", "--rebase", "-X", "theirs", "origin", "main"], cwd=ROOT)
        code, out, _ = run(["git", "push", "origin", "HEAD:main"], cwd=ROOT)
        if code == 0:
            log("올림 완료 — 몇 분 뒤 사이트에 반영됩니다.", "ok")
            return 0
        time.sleep(3 * (attempt + 1))
    log("push 실패:\n" + out[-600:], "fail")
    return 1


def cmd_index(args) -> int:
    idx = report.build_index(config.load()["games"])
    log(f"results/index.json 생성: 실행 기록 {len(idx['runs'])}개", "ok")
    return 0


def cmd_notify(args) -> int:
    """게임별 최신 결과가 실패면 GitHub 이슈 열기·댓글, 다시 통과하면 닫기."""
    from gameqa import notify
    cfg = config.load()
    index = report.build_index(cfg["games"])
    repo_name = args.repo or os.environ.get("GITHUB_REPOSITORY") or _origin_repo()
    if not repo_name:
        log("저장소를 알 수 없습니다 (--repo OWNER/NAME)", "fail")
        return 1
    tok = notify.token()
    if not tok and not args.dry_run:
        log("GITHUB_TOKEN(또는 GH_TOKEN) 이 없어 이슈를 만들 수 없습니다. --dry-run 으로 할 일만 볼 수 있습니다.", "fail")
        return 1
    reader = notify.GitHub(repo_name, tok or "")
    open_issues = reader.open_issues() if tok else []

    def load_result(game, rid):
        return report.read_json(report.RESULTS / game / rid / "result.json")

    actions = notify.plan(index, open_issues)
    done = notify.execute(actions, repo_name, None if args.dry_run else reader, load_result)
    for line in done:
        log(("(dry run) " if args.dry_run else "") + line)
    if not done:
        log("알릴 것 없음 — 새로 실패했거나 해결된 게임이 없습니다.", "ok")
    return 0


def _origin_repo() -> str | None:
    code, out, _ = run(["git", "remote", "get-url", "origin"], cwd=ROOT)
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", out or "")
    return m.group(1) if m else None


def cmd_compact(args) -> int:
    """저장된 결과 줄이기: PNG 스크린샷 → JPG, 오래된 실행의 스크린샷 정리."""
    cfg = config.load()
    saved = 0
    for g in cfg["games"]:
        for run_dir in sorted((report.RESULTS / g["id"]).glob("*")):
            saved += report.compact_run(run_dir)
        report.prune(g["id"], g["keep_runs"], g["keep_shots"])
    report.build_index(cfg["games"])
    log(f"스크린샷 정리 완료 — {human_size(saved)} 줄임", "ok")
    return 0


def cmd_list(args) -> int:
    cfg = config.load()
    idx = report.build_index(cfg["games"])
    for g in cfg["games"]:
        runs = [r for r in idx["runs"] if r["game"] == g["id"]]
        last = runs[0] if runs else None
        state = f"{STATUS_KO[last['status']]:<5} {last['started'][:16]} {last['commit'].get('short') or ''}" if last else "기록 없음"
        flag = "" if g["enabled"] else " (꺼짐)"
        print(f"  {g['id']:<14} {g['type']:<6} {g['name']:<18} {state}{flag}")
    return 0


class _SiteHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        p = path.split("?", 1)[0].split("#", 1)[0]
        if p.startswith("/results/"):
            return str(ROOT / p.lstrip("/"))
        return str(ROOT / "site" / (p.lstrip("/") or "index.html"))

    def log_message(self, *a):
        pass


def cmd_serve(args) -> int:
    report.build_index(config.load()["games"])
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), _SiteHandler)
    url = f"http://localhost:{args.port}/"
    log(f"기록 사이트: {url}  (끝내려면 Ctrl+C)", "ok")
    if not args.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_doctor(args) -> int:
    cfg = config.load()
    ok = True
    code, out, _ = run(["git", "--version"])
    print(("  ✔ " if code == 0 else "  ✘ ") + (out.strip() or "git 없음"))
    ok &= code == 0
    from gameqa import unity
    for line in unity.doctor(cfg["local"]):
        print("  • " + line)
    try:
        import playwright  # noqa: F401
        print("  ✔ Playwright 설치됨 (웹게임 브라우저 검사 가능)")
    except ImportError:
        print("  ! Playwright 없음 → pip install playwright && python -m playwright install chromium")
    print()
    for g in cfg["games"]:
        if g["type"] != "unity":
            continue
        want = g.get("unity_version", "?")
        exe, used, exact = unity.find_unity(want, cfg["local"])
        mark = "✔" if exact else ("!" if exe else "✘")
        note = "" if exact else (f"→ {used} 로 대신 실행" if exe else "→ 설치 필요")
        print(f"  {mark} {g['id']:<14} Unity {want} {note}")
    print(f"\n  작업 폴더: {cfg['workspace']}")
    if cfg["workspace"].exists():
        print(f"  디스크 여유: {shutil.disk_usage(cfg['workspace']).free / 1e9:.0f}GB")
    return 0 if ok else 1


def cmd_schedule(args) -> int:
    if not IS_WINDOWS:
        log("schedule 명령은 Windows 작업 스케줄러용입니다. macOS/Linux 는 cron 에 다음을 등록하세요:", "warn")
        print(f"  30 3 * * * cd {ROOT} && {sys.executable} qa.py run --changed-only --publish")
        return 1
    name = "GameQA_Daily"
    if args.remove:
        code, out, _ = run(["schtasks", "/Delete", "/TN", name, "/F"])
        log(out.strip(), "ok" if code == 0 else "fail")
        return code
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe") if args.hidden and py.with_name("pythonw.exe").exists() else py
    task = f'cmd /c cd /d "{ROOT}" && "{pyw}" qa.py run --changed-only --publish > "{ROOT / "workspace" / "last_run.log"}" 2>&1'
    (ROOT / "workspace").mkdir(exist_ok=True)
    code, out, _ = run(["schtasks", "/Create", "/SC", "DAILY", "/ST", args.time, "/TN", name, "/TR", task, "/F"])
    log(out.strip(), "ok" if code == 0 else "fail")
    if code == 0:
        log(f"매일 {args.time} 에 새 커밋이 있는 게임을 검사하고 결과를 올립니다. (PC 가 켜져 있어야 함)")
    return code


def main() -> int:
    ap = argparse.ArgumentParser(prog="qa.py", description="게임 자동 QA")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="QA 실행")
    r.add_argument("games", nargs="*", help="게임 id (비우면 전체)")
    r.add_argument("--type", choices=["unity", "web"], help="이 종류의 게임만")
    r.add_argument("--build", action="store_true", help="플레이어 빌드까지 확인")
    r.add_argument("--changed-only", action="store_true", help="새 커밋이 있는 게임만")
    r.add_argument("--static-only", action="store_true", help="Unity/브라우저 실행 없이 정적 검사만")
    r.add_argument("--no-fetch", action="store_true", help="저장소를 새로 받지 않고 작업 폴더 그대로 검사")
    r.add_argument("--seconds", type=int, help="씬마다 플레이할 초 (games.json 값 대신)")
    r.add_argument("--actions", type=int, help="웹게임 무작위 동작 횟수")
    r.add_argument("--seed", type=int, help="웹게임 무작위 시드 (재현용)")
    r.add_argument("--publish", action="store_true", help="끝나고 결과를 GitHub 에 올림")
    sub.add_parser("publish", help="results/ 를 커밋·푸시")
    sub.add_parser("index", help="results/index.json 다시 만들기")
    sub.add_parser("list", help="게임 목록과 최근 결과")
    n = sub.add_parser("notify", help="실패한 게임은 GitHub 이슈로 알리고, 해결되면 닫기")
    n.add_argument("--repo", help="OWNER/NAME (기본: GITHUB_REPOSITORY 또는 origin)")
    n.add_argument("--dry-run", action="store_true", help="이슈를 만들지 않고 할 일만 출력")
    sub.add_parser("compact", help="저장된 스크린샷을 JPG 로 줄이고 오래된 스크린샷 정리")
    s = sub.add_parser("serve", help="기록 사이트를 로컬에서 보기")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true")
    sub.add_parser("doctor", help="설치 상태 점검")
    sc = sub.add_parser("schedule", help="(Windows) 매일 자동 실행 등록")
    sc.add_argument("--time", default="03:30", help="HH:MM (기본 03:30)")
    sc.add_argument("--remove", action="store_true")
    sc.add_argument("--hidden", action="store_true", help="콘솔 창 없이 실행")
    args = ap.parse_args()
    os.chdir(ROOT)
    fn = {"run": cmd_run, "publish": cmd_publish, "index": cmd_index, "list": cmd_list, "compact": cmd_compact, "notify": cmd_notify,
          "serve": cmd_serve, "doctor": cmd_doctor, "schedule": cmd_schedule}.get(args.cmd)
    if fn is None:
        ap.print_help()
        return 0
    return fn(args)


if __name__ == "__main__":
    sys.exit(main())
