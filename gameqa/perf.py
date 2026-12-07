"""직전 실행과 성능 비교 — 평균 fps·메모리·최악 프레임이 크게 나빠지면 경고.

배치 모드 에디터 수치라 절대값은 실제 성능이 아니다. 같은 PC·같은 에디터 버전의 직전 실행과
'변화량'만 본다. 기준은 소음(실행마다 ±10~20%)보다 넉넉하게 잡는다.
"""
from __future__ import annotations

from . import report
from .util import human_size, read_json

FPS_DROP = 0.30            # 평균 fps 가 30% 넘게 떨어짐
FPS_MIN_ABS = 5.0          # …그리고 5fps 넘게
MEM_RISE = 0.30            # 메모리가 30% 넘게 늘어남
MEM_MIN_ABS = 100 * 1024 * 1024   # …그리고 100MB 넘게
WORST_RISE = 2.0           # 최악 프레임이 2배 넘게 길어짐
WORST_MIN_MS = 200         # …그리고 200ms 이상일 때만 (짧은 끊김은 소음)


def previous_run(game_id: str, current: dict) -> dict | None:
    """비교 대상: 같은 게임·같은 실행 위치·같은 에디터 버전의 직전 실행 (실행 오류 제외, fps 기록 있는 것)."""
    best = None
    for res in (report.RESULTS / game_id).glob("*/result.json"):
        d = read_json(res)
        if not d or d.get("id") == current.get("id") or d.get("status") == "error":
            continue
        if d.get("started", "") >= current.get("started", ""):
            continue
        if d.get("host") != current.get("host"):
            continue
        if d.get("engine", {}).get("editor_used") != current.get("engine", {}).get("editor_used"):
            continue
        if not d.get("metrics", {}).get("fps_avg"):
            continue
        if best is None or d["started"] > best["started"]:
            best = d
    return best


def compare(cur: dict, prev: dict) -> list[str]:
    """두 실행의 metrics 를 비교해 나빠진 점을 문장으로 돌려준다."""
    out = []
    f0, f1 = prev.get("fps_avg"), cur.get("fps_avg")
    if f0 and f1 is not None and f1 < f0 * (1 - FPS_DROP) and f0 - f1 > FPS_MIN_ABS:
        out.append(f"평균 fps {f0:.0f} → {f1:.0f} ({(f1 / f0 - 1) * 100:+.0f}%)")
    m0, m1 = prev.get("memory_bytes"), cur.get("memory_bytes")
    if m0 and m1 and m1 > m0 * (1 + MEM_RISE) and m1 - m0 > MEM_MIN_ABS:
        out.append(f"메모리 {human_size(m0)} → {human_size(m1)} ({(m1 / m0 - 1) * 100:+.0f}%)")
    w0, w1 = prev.get("worst_frame_ms"), cur.get("worst_frame_ms")
    if w0 and w1 and w1 >= WORST_MIN_MS and w1 > w0 * WORST_RISE:
        out.append(f"최악 프레임 {w0:.0f}ms → {w1:.0f}ms (×{w1 / w0:.1f})")
    return out


def run_perf_check(rep) -> None:
    """스모크 플레이 지표가 있으면 직전 실행과 비교해 검사 항목을 추가한다."""
    cur = rep.data
    if not cur["metrics"].get("fps_avg"):
        return
    c = rep.check("perf.compare", "성능 변화 (직전 실행 대비)", "smoke")
    prev = previous_run(cur["game"], cur)
    if prev is None:
        c.set("skip", "비교할 직전 실행이 없습니다 (같은 PC·같은 Unity 버전 기록 필요)")
        return
    label = f"직전 실행 {prev['id']} · {prev.get('commit', {}).get('short') or ''}".strip()
    worse = compare(cur["metrics"], prev.get("metrics", {}))
    if worse:
        c.set("warn", f"직전 실행보다 성능이 크게 나빠짐 {len(worse)}건", worse + [label])
    else:
        c.set("pass", "직전 실행 대비 큰 변화 없음", [label])
