"""웹게임 QA: 정적 검사 + 헤드리스 브라우저(Playwright)로 실제 실행.

- 로컬 HTTP 서버로 게임 폴더를 띄워서 검사한다 (배포 사이트를 건드리지 않음).
- 다른 사이트로 나가는 쓰기 요청(Firestore, Apps Script, 분석 등)은 막는다. 실제 DB 에 QA 데이터가 쌓이지 않게.
- 데스크톱/모바일 화면 스크린샷, 무작위 클릭(몽키 테스트), 새로고침(세이브 호환) 확인.
"""
from __future__ import annotations

import functools
import http.server
import os
import random
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from .report import RunReport
from .repo import tracked_files
from .static_checks import run_large_files
from .util import human_size, log

REF_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"'#?]+)["']""", re.I)
CLICKABLE = ("button:visible, [role=button]:visible, a[href^='#']:visible, input[type=button]:visible, "
             "input[type=submit]:visible, [onclick]:visible, .btn:visible, label:visible")
PROGRESS_RE = re.compile(r"시작|다음|확인|계속|진행|선택|결정|넘기|좋아|출발|도전|start|next|continue|ok\b|play|go\b", re.I)


def run_web_static(rep: RunReport, repo_path: Path, game: dict) -> None:
    root = repo_path / game.get("web_root", "")
    entry = root / game.get("entry", "index.html")
    t = time.time()
    c = rep.check("static.web", "HTML / 로컬 파일 참조", "static")
    if not entry.exists():
        c.set("fail", f"{entry.name} 없음")
        return
    html = entry.read_text(encoding="utf-8", errors="replace")
    files = set(tracked_files(repo_path))
    missing = []
    for ref in sorted(set(REF_RE.findall(html))):
        if re.match(r"^(https?:|//|data:|mailto:|tel:|javascript:)", ref) or "${" in ref or "{{" in ref:
            continue
        rel = os.path.normpath(os.path.join(game.get("web_root", ""), ref.lstrip("/"))).replace("\\", "/")
        if rel not in files and not (repo_path / rel).exists():
            missing.append(ref)
    scripts = len(re.findall(r"<script\b", html, re.I))
    inline_js = sum(len(m) for m in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S | re.I))
    rep.metric("html_bytes", len(html.encode("utf-8")))
    rep.metric("inline_js_bytes", inline_js)
    details = [f"참조한 파일이 저장소에 없음: {m}" for m in missing]
    if "<meta name=\"viewport\"" not in html and "<meta name='viewport'" not in html:
        details.append("viewport 메타 태그 없음 — 모바일에서 작게 보일 수 있음")
    c.set("fail" if missing else ("warn" if details else "pass"),
          f"{entry.name} {human_size(len(html.encode()))} · <script> {scripts}개 · 깨진 참조 {len(missing)}개",
          details, time.time() - t)
    for m in missing:
        rep.issue("static", "error", f"없는 파일 참조: {m}")
    run_large_files(rep, repo_path)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def _serve(root: Path):
    handler = functools.partial(_QuietHandler, directory=str(root))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _chromium_path(local: dict) -> str | None:
    p = local.get("chromium_path") or os.environ.get("GAMEQA_CHROMIUM")
    if p and Path(p).exists():
        return p
    return None


def run_web_browser(rep: RunReport, repo_path: Path, game: dict, cfg: dict, opts) -> None:
    c = rep.check("web.play", "브라우저 실행 + 무작위 플레이", "smoke")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        c.set("skip", "Playwright 가 없습니다: pip install playwright && python -m playwright install chromium")
        return
    root = repo_path / game.get("web_root", "")
    srv, base = _serve(root)
    url = f"{base}/{game.get('entry', 'index.html')}"
    origin = urlparse(base).netloc
    allow_hosts = set(game.get("allow_hosts", []))
    seed = opts.seed if opts.seed is not None else int(time.time()) % 100000
    rng = random.Random(seed)
    events: list[dict] = []
    blocked: dict[str, int] = {}
    state = {"action": "페이지 로드"}
    shots_dir = rep.dir / "shots"
    shots_dir.mkdir(exist_ok=True)
    t0 = time.time()

    def on_console(msg):
        if msg.type in ("error", "warning"):
            events.append({"kind": "console." + msg.type, "text": msg.text, "at": state["action"],
                           "where": str(msg.location.get("url", "")).replace(base, "") + f":{msg.location.get('lineNumber', '')}"})

    def on_pageerror(err):
        events.append({"kind": "pageerror", "text": str(err), "stack": getattr(err, "stack", "") or "", "at": state["action"]})

    def on_requestfailed(req):
        if urlparse(req.url).netloc == origin:
            events.append({"kind": "requestfailed", "text": f"{req.url.replace(base, '')} ({req.failure})", "at": state["action"]})

    def on_response(resp):
        if urlparse(resp.url).netloc == origin and resp.status >= 400:
            events.append({"kind": "http", "text": f"{resp.status} {resp.url.replace(base, '')}", "at": state["action"]})

    def router(route):
        req = route.request
        host = urlparse(req.url).netloc
        if host == origin or host in allow_hosts:
            return route.continue_()
        # 외부: 스크립트·스타일·글꼴·이미지 읽기만 허용, 나머지(데이터 쓰기·API·분석)는 차단
        if req.method == "GET" and req.resource_type in ("script", "stylesheet", "font", "image", "media"):
            return route.continue_()
        blocked[host] = blocked.get(host, 0) + 1
        return route.abort("blockedbyclient")

    actions_done = 0
    metrics = {}
    shots = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=_chromium_path(cfg["local"]),
                                        args=["--no-sandbox"] if os.name != "nt" else [])
            # 1) 데스크톱 로드
            ctx = browser.new_context(viewport={"width": 1280, "height": 800}, locale="ko-KR")
            page = ctx.new_page()
            for ev, fn in (("console", on_console), ("pageerror", on_pageerror),
                           ("requestfailed", on_requestfailed), ("response", on_response)):
                page.on(ev, fn)
            page.on("dialog", lambda d: (events.append({"kind": "dialog", "text": f"{d.type}: {d.message[:200]}", "at": state["action"]}), d.accept()))
            page.route("**/*", router)
            t = time.time()
            page.goto(url, wait_until="load", timeout=60000)
            metrics["load_ms"] = round((time.time() - t) * 1000)
            page.wait_for_timeout(1500)
            perf = page.evaluate("""() => {
                const n = performance.getEntriesByType('navigation')[0] || {};
                return {dcl: Math.round(n.domContentLoadedEventEnd || 0), dom: document.getElementsByTagName('*').length,
                        heap: (performance.memory && performance.memory.usedJSHeapSize) || 0, title: document.title};
            }""")
            metrics.update({"dom_content_loaded_ms": perf["dcl"], "dom_nodes": perf["dom"], "js_heap_bytes": perf["heap"]})
            page.screenshot(path=str(shots_dir / "01_desktop.jpg"), type="jpeg", quality=80)
            shots.append("01_desktop.jpg")

            # 2) 몽키 테스트
            n_actions = opts.actions or game.get("monkey_actions", 80)
            visited_texts = {}
            for i in range(n_actions):
                if urlparse(page.url).netloc != origin:
                    page.goto(url, wait_until="load")
                try:
                    els = page.locator(CLICKABLE).all()
                except Exception:
                    els = []
                els = [e for e in els[:400]]
                if not els:
                    page.mouse.click(rng.randint(50, 1230), rng.randint(50, 750))
                    state["action"] = f"{i + 1}번째 동작: 빈 곳 클릭"
                else:
                    # 진행 버튼(시작·다음·확인…)을 자주, 그다음 덜 눌러 본 버튼을 우선 (새 화면 탐색)
                    rng.shuffle(els)
                    pick = None
                    if rng.random() < 0.4:
                        for e in els[:60]:
                            try:
                                txt = (e.inner_text(timeout=200) or "").strip()[:40]
                            except Exception:
                                continue
                            if PROGRESS_RE.search(txt) and visited_texts.get(txt, 0) < 8:
                                pick = (e, txt)
                                break
                    for e in ([] if pick else els[:25]):
                        try:
                            txt = (e.inner_text(timeout=300) or e.get_attribute("aria-label") or "").strip()[:40]
                        except Exception:
                            continue
                        if visited_texts.get(txt, 0) < 3:
                            pick = (e, txt)
                            break
                    if pick is None:
                        e = els[0]
                        try:
                            pick = (e, (e.inner_text(timeout=300) or "").strip()[:40])
                        except Exception:
                            continue
                    e, txt = pick
                    visited_texts[txt] = visited_texts.get(txt, 0) + 1
                    state["action"] = f"{i + 1}번째 동작: '{txt or '(텍스트 없음)'}' 클릭"
                    try:
                        e.click(timeout=1500, no_wait_after=True)
                    except Exception:
                        pass
                # 입력창이 보이면 가끔 글자 넣기
                if rng.random() < 0.15:
                    try:
                        inp = page.locator("input[type=text]:visible, input:not([type]):visible, textarea:visible").first
                        if inp.count():
                            inp.fill(rng.choice(["QA테스트", "a" * 30, "😀", "12345", ""]), timeout=800)
                            state["action"] += " + 입력"
                    except Exception:
                        pass
                page.wait_for_timeout(rng.randint(120, 320))
                actions_done += 1
                if (i + 1) % max(1, n_actions // 3) == 0 and len(shots) < 4:
                    name = f"{len(shots) + 1:02d}_monkey_{i + 1}.jpg"
                    page.screenshot(path=str(shots_dir / name), type="jpeg", quality=80)
                    shots.append(name)
            metrics["unique_buttons"] = len(visited_texts)

            # 3) 새로고침 — 저장된 상태로 다시 열어도 문제없는지
            state["action"] = "새로고침(저장 상태로 다시 열기)"
            page.reload(wait_until="load")
            page.wait_for_timeout(1500)
            ls = page.evaluate("() => { let n=0; for (let i=0;i<localStorage.length;i++){const k=localStorage.key(i); n+=k.length+(localStorage.getItem(k)||'').length;} return n; }")
            metrics["local_storage_bytes"] = ls
            page.screenshot(path=str(shots_dir / "08_reload.jpg"), type="jpeg", quality=80)
            shots.append("08_reload.jpg")
            ctx.close()

            # 4) 모바일 화면
            mctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                       is_mobile=True, has_touch=True, locale="ko-KR")
            mpage = mctx.new_page()
            mpage.on("pageerror", on_pageerror)
            mpage.route("**/*", router)
            state["action"] = "모바일 화면 로드"
            mpage.goto(url, wait_until="load", timeout=60000)
            mpage.wait_for_timeout(1200)
            mpage.evaluate("() => window.scrollTo(0, 0)")
            overflow = mpage.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            metrics["mobile_overflow_px"] = overflow
            mpage.screenshot(path=str(shots_dir / "09_mobile.jpg"), type="jpeg", quality=80)
            shots.append("09_mobile.jpg")
            mctx.close()
            browser.close()
    except Exception as e:  # 브라우저 자체 실패
        c.set("fail", f"브라우저 실행 실패: {str(e).splitlines()[0][:200]}", [str(e)[:2000]], time.time() - t0)
        srv.shutdown()
        return
    finally:
        srv.shutdown()

    for name in sorted(shots):
        rep.data["screenshots"].append("shots/" + name)
    for k, v in metrics.items():
        rep.metric(k, v)
    rep.metric("monkey_actions", actions_done)
    rep.metric("monkey_seed", seed)

    page_errors = [e for e in events if e["kind"] == "pageerror"]
    console_errors = [e for e in events if e["kind"] == "console.error" and "blockedbyclient" not in e["text"].lower()
                      and "ERR_BLOCKED_BY_CLIENT" not in e["text"]]
    http_errors = [e for e in events if e["kind"] in ("http", "requestfailed")]
    for e in page_errors:
        rep.issue("web", "error", e["text"], e.get("stack", ""), e["at"])
    for e in console_errors:
        rep.issue("web", "error", "console.error: " + e["text"], e.get("where", ""), e["at"])
    for e in http_errors:
        rep.issue("web", "error", "요청 실패: " + e["text"], "", e["at"])
    for e in events:
        if e["kind"] == "console.warning":
            rep.issue("web", "warning", e["text"], e.get("where", ""), e["at"])
    details = [f"동작 {actions_done}회 (시드 {seed} — 같은 시드로 다시 돌리면 같은 순서) · 서로 다른 버튼 {metrics.get('unique_buttons', 0)}개",
               f"로드 {metrics.get('load_ms')}ms · DOM {metrics.get('dom_nodes')}개 · JS 힙 {human_size(metrics.get('js_heap_bytes', 0))}",
               f"localStorage {human_size(metrics.get('local_storage_bytes', 0))}"]
    if blocked:
        details.append("차단한 외부 요청(실제 서버에 쓰지 않도록): " + ", ".join(f"{h} {n}회" for h, n in blocked.items()))
    if metrics.get("mobile_overflow_px", 0) > 4:
        details.append(f"모바일(390px)에서 가로 스크롤 생김: {metrics['mobile_overflow_px']}px 넘침")
    dialogs = [e for e in events if e["kind"] == "dialog"]
    if dialogs:
        details.append(f"알림창 {len(dialogs)}번 (자동 확인)")
    n_err = len(page_errors) + len(console_errors) + len(http_errors)
    if n_err:
        status = "fail"
    elif metrics.get("mobile_overflow_px", 0) > 4:
        status = "warn"
    else:
        status = "pass"
    c.set(status, f"오류 {n_err}건 · 동작 {actions_done}회 · 로드 {metrics.get('load_ms')}ms", details, time.time() - t0)
    log(f"브라우저 검사 끝: 오류 {n_err}건")
