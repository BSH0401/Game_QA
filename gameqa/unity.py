"""Unity 게임 QA: 컴파일 → 테스트 → 스모크 플레이(+스크린샷) → (선택) 빌드.

Unity 에디터를 -batchmode 로 실행한다. Unity 가 설치된 PC 에서만 동작하고,
없으면 해당 단계는 '건너뜀'으로 기록된다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from .report import RunReport, host_label
from .static_checks import build_scenes, unity_project_root
from .util import IS_WINDOWS, ROOT, human_size, log, read_json, run, sanitize, tail_lines, write_json

INJECT_SRC = ROOT / "gameqa" / "unity_injected"
INJECT_DIR = "Assets/__GameQA/Editor"
COMPILE_ERR_RE = re.compile(r"^(?P<file>[^\n(]+\.cs)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>CS\d+): (?P<msg>.+)$", re.M)
COMPILE_WARN_RE = re.compile(r"\.cs\(\d+,\d+\): warning CS\d+", re.M)
FATAL_HINTS = [
    # "[Licensing::...]" 줄은 정상 실행에도 항상 찍히므로 실패 문구만 본다
    (re.compile(r"No valid Unity Editor license|license is not valid|\[Licensing::\w+\] Error", re.I),
     "Unity 라이선스를 확인할 수 없습니다. Unity Hub 에 로그인하고 Personal 라이선스를 활성화해 두세요."),
    (re.compile(r"another Unity instance is running", re.I),
     "같은 프로젝트를 다른 Unity 가 열고 있습니다."),
    (re.compile(r"Aborting batchmode due to failure", re.I), "Unity 가 배치 모드 실행을 중단했습니다."),
]
DEFAULT_IGNORE = [
    r"^\[Licensing::",
    r"^Curl error",
    r"Unable to find style",
    r"^Microphone",
    r"FMOD failed to initialize the output device",
    r"^Shader warning",
]
# 게임 코드와 무관한 Unity 에디터 내부 예외 (스택으로 판별)
DEFAULT_IGNORE_STACK = [
    r"UnityEditor\.Search\.",   # 에디터 시작 시 검색 인덱스 초기화 버그 (6000.x)
]


# ───────────────────────── Unity 찾기 ─────────────────────────
def _editor_dirs(local: dict) -> list[Path]:
    dirs = [Path(p) for p in local.get("unity_editor_dirs", [])]
    if IS_WINDOWS:
        dirs.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Unity" / "Hub" / "Editor")
        sec = read_json(Path(os.environ.get("APPDATA", "")) / "UnityHub" / "secondaryInstallPath.json")
        if isinstance(sec, str) and sec:
            dirs.append(Path(sec))
    elif os.uname().sysname == "Darwin":
        dirs.append(Path("/Applications/Unity/Hub/Editor"))
    else:
        dirs.append(Path.home() / "Unity" / "Hub" / "Editor")
    return [d for d in dirs if d.exists()]


def _exe_in(version_dir: Path) -> Path | None:
    for rel in ("Editor/Unity.exe", "Unity.app/Contents/MacOS/Unity", "Editor/Unity"):
        p = version_dir / rel
        if p.exists():
            return p
    return None


def installed_versions(local: dict) -> dict[str, Path]:
    found = {}
    for ver, path in local.get("unity_paths", {}).items():
        if Path(path).exists():
            found[ver] = Path(path)
    for d in _editor_dirs(local):
        for v in d.iterdir():
            exe = _exe_in(v)
            if exe and v.name not in found:
                found[v.name] = exe
    return found


def _vkey(v: str):
    nums = re.findall(r"\d+", v)
    return tuple(int(n) for n in nums[:3]) + ((0 if "f" in v else -1),) + tuple(int(n) for n in nums[3:4])


def find_unity(version: str, local: dict) -> tuple[Path | None, str, bool]:
    """(실행 파일, 실제 버전, 정확히 같은 버전인지)."""
    env = os.environ.get("UNITY_PATH")
    if env and Path(env).exists():
        return Path(env), version, True
    inst = installed_versions(local)
    if version in inst:
        return inst[version], version, True
    if not inst:
        return None, "", False
    if not local.get("allow_unity_version_fallback", True):
        return None, "", False
    major_minor = ".".join(version.split(".")[:2])
    same = sorted([v for v in inst if v.startswith(major_minor + ".")], key=_vkey)
    pick = same[-1] if same else sorted(inst, key=_vkey)[-1]
    return inst[pick], pick, False


def project_version(proj: Path) -> str:
    text = (proj / "ProjectSettings" / "ProjectVersion.txt").read_text(encoding="utf-8", errors="replace") \
        if (proj / "ProjectSettings" / "ProjectVersion.txt").exists() else ""
    m = re.search(r"m_EditorVersion:\s*(\S+)", text)
    return m.group(1) if m else ""


# ───────────────────────── 세이브 보호 ─────────────────────────
def _company_product(proj: Path) -> tuple[str, str]:
    p = proj / "ProjectSettings" / "ProjectSettings.asset"
    text = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    def field(name, default):
        m = re.search(rf"^\s*{name}:\s*(.+)$", text, re.M)
        if not m:
            return default
        v = m.group(1).strip()
        if v.startswith('"') and v.endswith('"'):
            v = json.loads(v)  # YAML 큰따옴표 문자열의 \uXXXX 이스케이프 해석
        return v
    return field("companyName", "DefaultCompany"), field("productName", proj.name)


class SaveGuard:
    """QA 중에는 게임이 새 세이브로 시작하도록 실제 세이브를 잠시 옮겨 두었다가 되돌린다.

    - 데이터 폴더: Application.persistentDataPath
    - PlayerPrefs: Windows 레지스트리 / macOS plist / Linux prefs 파일
    """

    def __init__(self, game: dict, proj: Path, workspace: Path):
        self.company, self.product = _company_product(proj)
        self.backup = workspace / "_save_backup" / game["id"]
        home = Path.home()
        if IS_WINDOWS:
            self.data = home / "AppData" / "LocalLow" / self.company / self.product
            self.reg = rf"HKCU\Software\Unity\UnityEditor\{self.company}\{self.product}"
            self.prefs = None
        elif os.uname().sysname == "Darwin":
            self.data = home / "Library" / "Application Support" / self.company / self.product
            self.reg = None
            self.prefs = home / "Library" / "Preferences" / f"unity.{self.company}.{self.product}.plist"
        else:
            self.data = home / ".config" / "unity3d" / self.company / self.product
            self.reg = None
            self.prefs = None  # 같은 폴더 안에 있음

    def __enter__(self):
        self.restore_stale()
        self.backup.mkdir(parents=True, exist_ok=True)
        marker = {"data": self.data.exists(), "reg": False, "prefs": bool(self.prefs and self.prefs.exists())}
        if self.data.exists():
            shutil.move(str(self.data), str(self.backup / "data"))
        if self.reg:
            code, _, _ = run(["reg", "export", self.reg, str(self.backup / "prefs.reg"), "/y"])
            if code == 0:
                marker["reg"] = True
                run(["reg", "delete", self.reg, "/f"])
        if marker["prefs"]:
            shutil.move(str(self.prefs), str(self.backup / "prefs.plist"))
        write_json(self.backup / "marker.json", marker)
        return self

    def __exit__(self, *exc):
        self.restore_stale()
        return False

    def restore_stale(self):
        marker = read_json(self.backup / "marker.json")
        if marker is None:
            return
        # QA 가 만든 세이브 지우기
        if self.data.exists():
            shutil.rmtree(self.data, ignore_errors=True)
        if self.reg:
            run(["reg", "delete", self.reg, "/f"])
        if self.prefs and self.prefs.exists():
            self.prefs.unlink()
        # 원래 세이브 되돌리기
        if marker.get("data") and (self.backup / "data").exists():
            self.data.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(self.backup / "data"), str(self.data))
        if marker.get("reg") and (self.backup / "prefs.reg").exists():
            run(["reg", "import", str(self.backup / "prefs.reg")])
        if marker.get("prefs") and (self.backup / "prefs.plist").exists():
            shutil.move(str(self.backup / "prefs.plist"), str(self.prefs))
        (self.backup / "marker.json").unlink()


# ───────────────────────── 실행 ─────────────────────────
def _unity(exe: Path, proj: Path, logfile: Path, extra: list[str], timeout: float) -> tuple[int, str, float]:
    shutil.rmtree(proj / "Temp" / "GameQA", ignore_errors=True)
    if logfile.exists():
        logfile.unlink()
    cmd = [str(exe), "-batchmode", "-projectPath", str(proj), "-logFile", str(logfile), *extra]
    code, out, secs = run(cmd, cwd=proj, timeout=timeout)
    text = logfile.read_text(encoding="utf-8", errors="replace") if logfile.exists() else out
    return code, text, secs


def _fatal_hint(text: str) -> str | None:
    for rx, hint in FATAL_HINTS:
        if rx.search(text):
            return hint
    return None


def inject(proj: Path) -> None:
    dst = proj / INJECT_DIR
    dst.mkdir(parents=True, exist_ok=True)
    for f in INJECT_SRC.iterdir():
        if f.suffix in (".cs", ".asmdef"):
            shutil.copyfile(f, dst / f.name)


def remove_injected(proj: Path) -> None:
    shutil.rmtree(proj / "Assets" / "__GameQA", ignore_errors=True)
    meta = proj / "Assets" / "__GameQA.meta"
    if meta.exists():
        meta.unlink()


def run_unity(rep: RunReport, repo_path: Path, game: dict, cfg: dict, opts) -> None:
    proj = unity_project_root(repo_path, game)
    local = cfg["local"]
    version = project_version(proj) or game.get("unity_version", "")
    rep.data["engine"]["version"] = version
    exe, used, exact = find_unity(version, local)
    later = ["compile", "tests", "smoke"] + (["build"] if (opts.build or game.get("build")) else [])
    if exe is None:
        msg = (f"Unity {version} 를 찾지 못했습니다. Unity Hub 로 설치하거나 config.local.json 의 unity_paths 에 경로를 적어 주세요."
               if host_label().endswith("-pc") else "이 환경에는 Unity 가 없어 실행 검사를 건너뜁니다(정적 검사만).")
        for step in later:
            rep.check(f"unity.{step}", _STEP_NAMES[step], step).set("skip", msg)
        return
    if not exact:
        rep.note(f"Unity {version} 이 없어 {used} 로 실행했습니다(작업 폴더 사본만 업그레이드됨).")
    rep.data["engine"]["editor_used"] = used
    tmp = qa_out_dir(cfg, game)
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    step_timeout = game["step_timeout_min"] * 60

    inject(proj)
    try:
        with SaveGuard(game, proj, cfg["workspace"]):
            ok = _step_compile(rep, exe, proj, tmp, game, not exact)
            if not ok:
                for step in later[1:]:
                    rep.check(f"unity.{step}", _STEP_NAMES[step], step).set("skip", "컴파일 실패로 건너뜀")
                return
            if game.get("tests", True):
                _step_tests(rep, exe, proj, tmp, step_timeout)
            else:
                rep.check("unity.tests", _STEP_NAMES["tests"], "tests").set("skip", "games.json 에서 꺼 둠")
            _step_smoke(rep, exe, proj, tmp, game, opts)
            if "build" in later:
                _step_build(rep, exe, proj, tmp, game)
    finally:
        remove_injected(proj)


def qa_out_dir(cfg: dict, game: dict) -> Path:
    """Unity 실행 결과물 폴더. 프로젝트 Temp/ 밖이어야 한다:
    Unity 가 종료하면서 Temp/ 를 지워 smoke.json·log.jsonl 이 사라진다."""
    return Path(cfg["workspace"]) / "_qa_out" / game["id"]


_STEP_NAMES = {"compile": "스크립트 컴파일", "tests": "자동 테스트 (Unity Test Framework)",
               "smoke": "스모크 플레이 (실제 실행)", "build": "플레이어 빌드"}


def _step_compile(rep, exe, proj, tmp, game, upgrade) -> bool:
    c = rep.check("unity.compile", _STEP_NAMES["compile"], "compile")
    log("Unity 임포트·컴파일 중… (처음이면 Library 를 만드느라 오래 걸립니다)")
    first = not (proj / "Library").exists()
    timeout = game["import_timeout_min"] * 60 if first else game["step_timeout_min"] * 60
    extra = ["-quit", "-accept-apiupdate"]
    code, text, secs = _unity(exe, proj, tmp / "compile.log", extra, timeout)
    rep.metric("import_s" if first else "compile_s", round(secs))
    errors = {}
    for m in COMPILE_ERR_RE.finditer(text):
        key = (m["file"].strip(), m["line"], m["code"])
        errors[key] = m
    warnings = len(set(COMPILE_WARN_RE.findall(text)))
    rep.metric("compile_errors", len(errors))
    rep.metric("compile_warnings", warnings)
    for (f, line, code_), m in errors.items():
        rep.issue("compile", "error", f"{code_}: {m['msg'].strip()}", context=f"{f}:{line}")
    hint = _fatal_hint(text)
    if code == -9:
        c.set("fail", f"시간 초과({secs / 60:.0f}분)", [tail_lines(text, 40)], secs)
        rep.add_text("compile_log_tail.txt", tail_lines(text, 400))
        return False
    if errors:
        c.set("fail", f"컴파일 오류 {len(errors)}개 · 경고 {warnings}개",
              [f"{f}:{line}  {code_} {m['msg'].strip()}" for (f, line, code_), m in errors.items()], secs)
        rep.add_text("compile_log_tail.txt", tail_lines(text, 400))
        return False
    if code != 0:
        c.set("fail", hint or f"Unity 가 오류 코드 {code} 로 끝남", [tail_lines(text, 40)], secs)
        rep.add_text("compile_log_tail.txt", tail_lines(text, 400))
        return False
    c.set("pass", f"오류 0 · 경고 {warnings}개 · {secs:.0f}초", None, secs)
    return True


def _test_platforms(proj: Path) -> list[str]:
    plats = set()
    for a in (proj / "Assets").rglob("*.asmdef"):
        if "__GameQA" in a.parts:
            continue
        d = read_json(a) or {}
        refs = " ".join(d.get("references", []) + d.get("precompiledReferences", []) + d.get("optionalUnityReferences", []))
        if "TestRunner" in refs or "nunit" in refs.lower() or "TestAssemblies" in refs:
            plats.add("EditMode" if d.get("includePlatforms") == ["Editor"] else "PlayMode")
    return sorted(plats)


def _step_tests(rep, exe, proj, tmp, timeout):
    c = rep.check("unity.tests", _STEP_NAMES["tests"], "tests")
    plats = _test_platforms(proj)
    if not plats:
        c.set("skip", "테스트 어셈블리가 없습니다 (Tests 폴더 + .asmdef 를 만들면 자동으로 실행됩니다)")
        return
    total = passed = failed = skipped = 0
    details, secs_all = [], 0.0
    status = "pass"
    for plat in plats:
        log(f"Unity {plat} 테스트 실행 중…")
        xml = tmp / f"tests_{plat}.xml"
        if xml.exists():
            xml.unlink()
        code, text, secs = _unity(exe, proj, tmp / f"tests_{plat}.log",
                                  ["-runTests", "-testPlatform", plat, "-testResults", str(xml)], timeout)
        secs_all += secs
        if not xml.exists():
            status = "fail"
            details.append(f"[{plat}] 결과 파일 없음 (종료 코드 {code}). " + (_fatal_hint(text) or ""))
            rep.add_text(f"tests_{plat}_log_tail.txt", tail_lines(text, 300))
            continue
        rep.add_file(xml, f"tests_{plat}.xml")
        t, p, f, s, fails = _parse_nunit(xml)
        total += t; passed += p; failed += f; skipped += s
        for name, msg, stack in fails:
            details.append(f"[{plat}] 실패: {name} — {msg.splitlines()[0] if msg else ''}")
            rep.issue("tests", "error", f"테스트 실패: {name}", stack=f"{msg}\n{stack}")
        if f:
            status = "fail"
    rep.metric("tests_total", total)
    rep.metric("tests_failed", failed)
    c.set(status, f"{total}개 중 통과 {passed} · 실패 {failed} · 건너뜀 {skipped}", details, secs_all)


def _parse_nunit(xml: Path):
    import xml.etree.ElementTree as ET
    root = ET.parse(xml).getroot()
    g = lambda k: int(root.get(k, "0") or 0)  # noqa: E731
    fails = []
    for tc in root.iter("test-case"):
        if tc.get("result") == "Failed":
            fail = tc.find("failure")
            msg = (fail.findtext("message") or "") if fail is not None else ""
            stack = (fail.findtext("stack-trace") or "") if fail is not None else ""
            fails.append((tc.get("fullname") or tc.get("name"), msg.strip(), stack.strip()))
    return g("total"), g("passed"), g("failed"), g("skipped"), fails


def _expand(args: list[str], game_out: Path) -> list[str]:
    return [a.replace("{game_out}", str(game_out)) for a in args]


def _step_smoke(rep, exe, proj, tmp, game, opts):
    c = rep.check("unity.smoke", _STEP_NAMES["smoke"], "smoke")
    seconds = opts.seconds or game["smoke_seconds"]
    scenes = game.get("scenes") or build_scenes(proj)
    game_out = tmp / "game_out"
    game_out.mkdir(exist_ok=True)
    args = ["-executeMethod", "GameQA.GameQARunner.Smoke", "-gameqaOut", str(tmp),
            "-gameqaSeconds", str(seconds), "-gameqaShots", str(game["screenshots"])]
    if game.get("scenes"):
        args += ["-gameqaScenes", ";".join(game["scenes"])]
    args += _expand(game.get("smoke_args", []), game_out)
    n_scenes = max(1, len(scenes))
    timeout = n_scenes * (seconds + 240) + 600
    log(f"스모크 플레이: 씬 {n_scenes}개 × {seconds}초 (게임 인자: {' '.join(game.get('smoke_args', [])) or '없음'})")
    code, text, secs = _unity(exe, proj, tmp / "smoke.log", args, timeout)
    smoke = read_json(tmp / "smoke.json")
    entries = _read_jsonl(tmp / "log.jsonl")
    ignore = [re.compile(p) for p in DEFAULT_IGNORE + game.get("ignore_patterns", [])]
    ignore_stack = [re.compile(p) for p in DEFAULT_IGNORE_STACK]
    errs = warns = 0
    for e in entries:
        if e.get("phase") == "QA" or any(rx.search(e.get("message", "")) for rx in ignore):
            continue
        if any(rx.search(e.get("stack", "")) for rx in ignore_stack):
            continue
        typ = e.get("type")
        where = f"{e.get('scene', '')} · {e.get('phase')} · {e.get('t', 0)}초"
        if typ in ("Error", "Exception", "Assert"):
            sev = "warning" if e.get("phase") == "capture" else "error"
            errs += sev == "error"
            rep.issue("smoke", sev, e.get("message", ""), e.get("stack", ""), where)
        elif typ == "Warning" and e.get("phase") == "play":
            warns += 1
            rep.issue("smoke", "warning", e.get("message", ""), e.get("stack", ""), where)
    if not entries and not smoke:
        # 실행기가 아예 못 돌았을 때: Unity 로그에서 예외 줄이라도 뽑는다
        for m in re.finditer(r"^(\w*Exception: .+)$", text, re.M):
            errs += 1
            rep.issue("smoke", "error", m.group(1))
    for f in sorted([*tmp.glob("scene*_*.jpg"), *tmp.glob("scene*_*.png")]):
        rep.add_file(f, "shots/" + f.name, kind="screenshot")
    _collect_game_out(rep, game_out, game)
    rep.add_file(tmp / "log.jsonl", "smoke_events.jsonl")
    _judge_smoke(rep, c, smoke, errs, warns, text, code, secs, seconds)


def _scene_doubts(s: dict) -> list[str]:
    """플레이는 됐지만 검사가 제대로 됐는지 의심스러운 점 (통과로 넘기면 안 되는 것)."""
    doubts = []
    if s.get("frames", 0) <= 1:
        doubts.append("프레임이 진행되지 않음(0프레임) — 실제로 플레이되지 않았습니다")
    if s.get("cameras") == 0:
        doubts.append("렌더링하는 카메라가 없음 — 화면에 아무것도 안 나옵니다")
    shots = len(s.get("screenshots") or [])
    if shots and s.get("blankShots", 0) >= shots:
        doubts.append(f"스크린샷 {shots}장이 모두 한 가지 색(검은 화면 등)")
    return doubts


def _judge_smoke(rep, c, smoke, errs, warns, text, code, secs, seconds):
    ok = smoke is not None and not smoke.get("compileFailed") and not errs
    rep.add_text("smoke_log_tail.txt", tail_lines(text, 200 if ok else 500))

    details, entered, fps, doubts = [], 0, [], []
    for s in (smoke or {}).get("scenes", []):
        label = Path(s["scene"]).stem if s["scene"] else "(빈 씬)"
        if s.get("entered"):
            entered += 1
            fps.append(s["fpsAvg"])
            details.append(f"{label}: {s['seconds']:.0f}초 · {s['frames']}프레임 · 평균 {s['fpsAvg']:.0f}fps · "
                           f"최악 {s['worstFrameMs']:.0f}ms · 메모리 {human_size(s['memoryBytes'])} · 오류 {s['errors']} · 경고 {s['warnings']}"
                           + (f" · {s['note']}" if s.get("note") else ""))
            rep.metric("memory_bytes", max(rep.data["metrics"].get("memory_bytes", 0), s["memoryBytes"]))
            rep.metric("worst_frame_ms", round(max(rep.data["metrics"].get("worst_frame_ms", 0), s["worstFrameMs"])))
            for d in _scene_doubts(s):
                doubts.append(f"{label}: {d}")
        else:
            details.append(f"{label}: 실행 못 함 — {s.get('note', '')}")
    if fps:
        rep.metric("fps_avg", round(sum(fps) / len(fps), 1))
    rep.metric("smoke_errors", errs)
    rep.metric("smoke_warnings", warns)
    if smoke is None:
        hint = _fatal_hint(text) or ("시간 초과" if code == -9 else f"Unity 종료 코드 {code}")
        c.set("fail", f"스모크 플레이가 끝까지 돌지 못함 — {hint}", details + [tail_lines(text, 30)], secs)
    elif smoke.get("compileFailed"):
        c.set("fail", "컴파일 오류 때문에 플레이할 수 없음", details, secs)
    elif entered == 0:
        c.set("fail", "어떤 씬도 플레이 모드에 들어가지 못함", details, secs)
    elif errs:
        c.set("fail", f"플레이 중 오류·예외 {errs}건 (씬 {entered}개)", details, secs)
    elif doubts:
        c.set("warn", f"씬 {entered}개 플레이 — 제대로 검사됐는지 의심스러움 {len(doubts)}건", doubts + details, secs)
    elif any(s.get("note") for s in smoke.get("scenes", [])):
        c.set("warn", f"씬 {entered}개 플레이 — 확인 필요한 메모 있음", details, secs)
    else:
        c.set("pass", f"씬 {entered}개 × {seconds}초 플레이 · 오류 0 · 경고 {warns}", details, secs)


def _collect_game_out(rep, game_out: Path, game: dict):
    """게임 자체 자동 테스트(-playtest 등)가 남긴 결과물 수집."""
    files = [f for f in game_out.rglob("*") if f.is_file()]
    if not files:
        return
    pngs = sorted(f for f in files if f.suffix.lower() == ".png")
    for f in pngs[:12]:
        rep.add_file(f, "shots/game_" + f.name, kind="screenshot")
    rx = re.compile(game["report_problem_regex"]) if game.get("report_problem_regex") else None
    problems = []
    for f in files:
        if f.suffix.lower() in (".txt", ".log", ".json", ".csv") and f.stat().st_size < 2_000_000:
            text = f.read_text(encoding="utf-8", errors="replace")
            rep.add_text("game_" + f.name, text[:300_000])
            if rx:
                problems += [f"{f.name}: {ln.strip()}" for ln in text.splitlines() if rx.search(ln)]
    if rx:
        c = rep.check("game.selftest", game.get("selftest_name", "게임 자체 자동 테스트"), "smoke")
        for p in problems:
            rep.issue("selftest", "warning", p)
        c.set("warn" if problems else "pass", f"보고된 문제 {len(problems)}건", problems[:100])


def _step_build(rep, exe, proj, tmp, game):
    c = rep.check("unity.build", _STEP_NAMES["build"], "build")
    log("플레이어 빌드 확인 중…")
    args = ["-executeMethod", "GameQA.GameQARunner.Build", "-gameqaOut", str(tmp)]
    if game.get("scenes"):
        args += ["-gameqaScenes", ";".join(game["scenes"])]
    code, text, secs = _unity(exe, proj, tmp / "build.log", args, game["import_timeout_min"] * 60)
    b = read_json(tmp / "build.json")
    if not b:
        c.set("fail", _fatal_hint(text) or f"빌드 결과 없음 (종료 코드 {code})", [tail_lines(text, 40)], secs)
        rep.add_text("build_log_tail.txt", tail_lines(text, 400))
        return
    rep.metric("build_bytes", b.get("size"))
    rep.metric("build_s", b.get("seconds"))
    for m in b.get("messages", []):
        rep.issue("build", "error", m)
    if b.get("result") == "Succeeded":
        c.set("pass", f"{b.get('target')} 빌드 성공 · {human_size(b.get('size', 0))} · {b.get('seconds')}초", None, secs)
    else:
        c.set("fail", f"빌드 실패 ({b.get('result')}) · 오류 {b.get('errors')}", b.get("messages", []), secs)
        rep.add_text("build_log_tail.txt", tail_lines(text, 400))


def _read_jsonl(path: Path) -> list[dict]:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def doctor(local: dict) -> list[str]:
    inst = installed_versions(local)
    if not inst:
        return ["Unity: 설치된 에디터를 찾지 못함 (Unity Hub 기본 경로 / config.local.json 의 unity_paths 확인)"]
    return [f"Unity {v}: {sanitize(str(p))}" for v, p in sorted(inst.items(), key=lambda kv: _vkey(kv[0]))]

