/* 게임 QA 기록 사이트 — results/index.json 과 각 실행의 result.json 을 읽어 그린다. 빌드 과정 없음. */
"use strict";

const STATUS = {
  pass: { ko: "통과", icon: "✓" }, warn: { ko: "경고", icon: "!" }, fail: { ko: "실패", icon: "✕" },
  error: { ko: "실행 오류", icon: "⚠" }, skip: { ko: "건너뜀", icon: "–" },
};
const CATEGORY_KO = { static: "정적 검사", compile: "컴파일", tests: "테스트", smoke: "실행", build: "빌드" };
const HOST_KO = { "github-actions": "GitHub Actions", cloud: "클라우드", "windows-pc": "Windows PC", "darwin-pc": "Mac", "linux-pc": "Linux PC" };
const app = document.getElementById("app");
const tip = document.getElementById("tip");
let INDEX = null;
const cache = new Map();
const ui = { status: "all", q: "" };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const badge = (s) => `<span class="badge ${s || "none"}"><span aria-hidden="true">${STATUS[s]?.icon ?? "·"}</span>${STATUS[s]?.ko ?? "기록 없음"}</span>`;
const fmtDate = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getFullYear()}.${String(d.getMonth() + 1).padStart(2, "0")}.${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};
const ago = (iso) => {
  const m = (Date.now() - new Date(iso)) / 60000;
  if (m < 60) return `${Math.max(1, Math.round(m))}분 전`;
  if (m < 1440) return `${Math.round(m / 60)}시간 전`;
  return `${Math.round(m / 1440)}일 전`;
};
const dur = (s) => (s == null ? "" : s < 60 ? `${Math.round(s)}초` : `${Math.floor(s / 60)}분 ${Math.round(s % 60)}초`);
const size = (n) => {
  if (n == null) return "–";
  const u = ["B", "KB", "MB", "GB"]; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)}${u[i]}`;
};
const num = (n) => (n == null ? "–" : Number(n).toLocaleString("ko-KR"));
const runUrl = (r) => `#/run/${encodeURIComponent(r.game)}/${encodeURIComponent(r.id)}`;
const asset = (game, id, rel) => `results/${encodeURIComponent(game)}/${encodeURIComponent(id)}/${rel.split("/").map(encodeURIComponent).join("/")}`;

async function loadIndex() {
  const res = await fetch("results/index.json", { cache: "no-store" });
  if (!res.ok) throw new Error("results/index.json 을 읽지 못했습니다");
  INDEX = await res.json();
  document.getElementById("generated").textContent = `갱신 ${fmtDate(INDEX.generated)}`;
}
async function loadRun(game, id) {
  const key = `${game}/${id}`;
  if (!cache.has(key)) {
    const res = await fetch(asset(game, id, "result.json"), { cache: "no-store" });
    if (!res.ok) throw new Error("실행 기록을 찾지 못했습니다");
    cache.set(key, await res.json());
  }
  return cache.get(key);
}
const runsOf = (game) => INDEX.runs.filter((r) => r.game === game); // 최신순
const gameOf = (id) => INDEX.games.find((g) => g.id === id) || { id, name: id, type: "?" };

/* ───────────── 대시보드 ───────────── */
function renderHome() {
  const games = INDEX.games;
  const latest = games.map((g) => ({ g, r: runsOf(g.id)[0] }));
  const tested = latest.filter((x) => x.r);
  const passing = tested.filter((x) => x.r.status === "pass" || x.r.status === "warn").length;
  const openErrors = tested.reduce((a, x) => a + (x.r.metrics?.errors || 0), 0);
  const weekAgo = Date.now() - 7 * 864e5;
  // 꺼 둔 게임(games.json enabled:false)의 예전 기록은 요약에서 뺀다
  const ids = new Set(games.map((g) => g.id));
  const activeRuns = INDEX.runs.filter((r) => ids.has(r.game));
  const week = activeRuns.filter((r) => new Date(r.started) >= weekAgo);
  const lastRun = activeRuns[0];

  const q = ui.q.trim().toLowerCase();
  const shown = latest.filter(({ g, r }) =>
    (ui.status === "all" || (ui.status === "none" ? !r : r && r.status === ui.status)) &&
    (!q || `${g.name} ${g.id} ${g.description || ""}`.toLowerCase().includes(q)));

  const counts = { all: games.length };
  for (const { r } of latest) { const k = r ? r.status : "none"; counts[k] = (counts[k] || 0) + 1; }
  const filterBtn = (k, label) => `<button data-f="${k}" aria-pressed="${ui.status === k}">${label} ${counts[k] || 0}</button>`;

  app.innerHTML = `
    <h1>전체 게임</h1>
    <p class="muted">게임마다 최신 커밋을 받아 자동으로 컴파일·테스트·실행해 본 기록입니다.</p>
    <div class="tiles">
      <div class="tile"><div class="k">최근 결과 통과</div><div class="v">${passing}/${tested.length}</div><div class="s">경고 포함 · 게임 ${games.length}개 중 ${tested.length}개 검사됨</div></div>
      <div class="tile"><div class="k">지금 남은 오류</div><div class="v">${num(openErrors)}</div><div class="s">게임별 최근 실행 기준</div></div>
      <div class="tile"><div class="k">최근 7일 실행</div><div class="v">${week.length}</div><div class="s">실패 ${week.filter((r) => r.status === "fail" || r.status === "error").length}회</div></div>
      <div class="tile"><div class="k">마지막 실행</div><div class="v" style="font-size:20px;margin-top:8px">${lastRun ? ago(lastRun.started) : "–"}</div><div class="s">${lastRun ? esc(gameOf(lastRun.game).name) + " · " + esc(HOST_KO[lastRun.host] || lastRun.host) : ""}</div></div>
    </div>
    <div class="filters" role="toolbar" aria-label="상태 필터">
      ${filterBtn("all", "전체")}${filterBtn("fail", "실패")}${filterBtn("error", "실행 오류")}${filterBtn("warn", "경고")}${filterBtn("pass", "통과")}${filterBtn("none", "기록 없음")}
      <input type="search" placeholder="게임 이름 검색" value="${esc(ui.q)}" aria-label="게임 검색">
    </div>
    ${shown.length ? `<div class="cards">${shown.map(({ g, r }) => card(g, r)).join("")}</div>`
      : `<div class="empty-state">조건에 맞는 게임이 없습니다.</div>`}`;

  app.querySelectorAll("[data-f]").forEach((b) => b.addEventListener("click", () => { ui.status = b.dataset.f; renderHome(); }));
  const input = app.querySelector("input[type=search]");
  input.addEventListener("input", () => { ui.q = input.value; renderHome(); const i = app.querySelector("input[type=search]"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); });
  bindStripTips();
}

function card(g, r) {
  const runs = runsOf(g.id).slice(0, 30).reverse();
  const m = r?.metrics || {};
  const engine = g.type === "web" ? "웹" : `Unity ${esc(g.unity_version || "")}`;
  const perf = g.type === "web" ? `로드 <b>${m.load_ms != null ? m.load_ms + "ms" : "–"}</b>` : `평균 <b>${m.fps_avg != null ? m.fps_avg + "fps" : "–"}</b>`;
  const thumb = r?.thumb ? `<img class="thumb" loading="lazy" alt="${esc(g.name)} 최근 스크린샷" src="${asset(g.id, r.id, r.thumb)}">` : "";
  return `<a class="card" href="#/game/${encodeURIComponent(g.id)}">
    <div class="head"><div><div class="name">${esc(g.name)}<span class="engine">${engine}</span></div>
      <div class="meta">${esc(g.description || g.repo || "")}</div></div>${badge(r?.status)}</div>
    ${thumb}
    ${r ? `<div class="nums"><span>오류 <b>${num(m.errors)}</b></span><span>경고 <b>${num(m.warnings)}</b></span><span>${perf}</span>
      <span>검사 <b>${(r.check_counts?.pass || 0) + (r.check_counts?.warn || 0)}/${Object.entries(r.check_counts || {}).filter(([k]) => k !== "skip").reduce((a, [, v]) => a + v, 0)}</b></span></div>
      <div class="meta">${ago(r.started)} · <span class="mono">${esc(r.commit?.short || "")}</span> ${esc((r.commit?.message || "").slice(0, 46))}</div>
      <div class="strip" aria-label="최근 실행 ${runs.length}회">${runs.map((x) => `<i class="${x.status}" data-run="${esc(x.game)}/${esc(x.id)}"></i>`).join("")}</div>`
      : `<div class="meta">아직 검사 기록이 없습니다. <span class="mono">python qa.py run ${esc(g.id)}</span></div>`}
  </a>`;
}

function bindStripTips() {
  app.querySelectorAll(".strip i").forEach((el) => {
    const [game, id] = el.dataset.run.split("/");
    const r = INDEX.runs.find((x) => x.game === game && x.id === id);
    el.addEventListener("mouseenter", (e) => showTip(e, `${STATUS[r.status].icon} <b>${STATUS[r.status].ko}</b> · ${fmtDate(r.started)}<br>커밋 ${esc(r.commit?.short || "")} · 오류 ${num(r.metrics?.errors)}`));
    el.addEventListener("mousemove", moveTip);
    el.addEventListener("mouseleave", hideTip);
    el.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); location.hash = runUrl(r); });
  });
}
function showTip(e, html) { tip.innerHTML = html; tip.hidden = false; moveTip(e); }
function moveTip(e) {
  const pad = 14, w = tip.offsetWidth, h = tip.offsetHeight;
  let x = e.clientX + pad, y = e.clientY + pad;
  if (x + w > innerWidth - 8) x = e.clientX - w - pad;
  if (y + h > innerHeight - 8) y = e.clientY - h - pad;
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
}
function hideTip() { tip.hidden = true; }

/* ───────────── 게임 상세 ───────────── */
function renderGame(id) {
  const g = gameOf(id);
  const runs = runsOf(id);
  const chrono = runs.slice(0, 40).reverse();
  const perfChart = g.type === "web"
    ? lineChart("로드 시간", "실행마다 · ms (낮을수록 좋음)", chrono, (r) => r.metrics?.load_ms, (v) => `${num(v)}ms`)
    : lineChart("평균 프레임", "스모크 플레이 중 · fps (배치 모드 참고값)", chrono, (r) => r.metrics?.fps_avg, (v) => `${v}fps`);
  app.innerHTML = `
    <div class="crumb"><a href="#/">전체 게임</a> › ${esc(g.name)}</div>
    <div class="runhead"><h1>${esc(g.name)}</h1>${badge(runs[0]?.status)}</div>
    <div class="kv"><span>저장소 <b>${g.repo ? `<a href="https://github.com/${esc(g.repo)}" target="_blank" rel="noopener">${esc(g.repo)}</a>` : "–"}</b></span>
      <span>엔진 <b>${g.type === "web" ? "웹 (HTML)" : "Unity " + esc(g.unity_version || "")}</b></span>
      ${g.url ? `<span>플레이 <b><a href="${esc(g.url)}" target="_blank" rel="noopener">${esc(g.url)}</a></b></span>` : ""}
      <span>기록 <b>${runs.length}회</b></span></div>
    <h2>추이</h2>
    <div class="charts">
      ${lineChart("오류 수", "실행마다 · 컴파일·실행·테스트 오류 합계", chrono, (r) => r.metrics?.errors, (v) => `${num(v)}건`)}
      ${perfChart}
    </div>
    <h2>실행 기록</h2>
    ${runs.length ? `<table><thead><tr><th>결과</th><th>실행 시각</th><th>커밋</th><th class="num">오류</th><th class="num">경고</th><th class="num">통과 검사</th><th class="num">걸린 시간</th><th>실행 위치</th></tr></thead><tbody>
      ${runs.map((r) => `<tr class="click" data-href="${runUrl(r)}"><td>${badge(r.status)}</td><td>${fmtDate(r.started)}</td>
        <td><span class="mono">${esc(r.commit?.short || "")}</span> ${esc((r.commit?.message || "").slice(0, 50))}</td>
        <td class="num">${num(r.metrics?.errors)}</td><td class="num">${num(r.metrics?.warnings)}</td>
        <td class="num">${(r.check_counts?.pass || 0) + (r.check_counts?.warn || 0)} / ${Object.entries(r.check_counts || {}).filter(([k]) => k !== "skip").reduce((a, [, v]) => a + v, 0)}</td>
        <td class="num">${dur(r.duration_s)}</td><td>${esc(HOST_KO[r.host] || r.host)}</td></tr>`).join("")}
      </tbody></table>` : `<div class="empty-state">아직 검사 기록이 없습니다. PC 에서 <span class="mono">python qa.py run ${esc(id)}</span> 를 실행하세요.</div>`}`;
  app.querySelectorAll("tr[data-href]").forEach((tr) => tr.addEventListener("click", () => (location.hash = tr.dataset.href)));
  bindCharts(chrono);
}

/* 단일 계열 선 그래프 (범례 없음 — 제목이 계열 이름) + 십자선 툴팁 */
function lineChart(title, sub, runs, get, fmt) {
  const pts = runs.map((r, i) => ({ i, v: get(r), r })).filter((p) => p.v != null && !Number.isNaN(p.v));
  const W = 560, H = 170, L = 40, R = 10, T = 10, B = 22;
  const id = "c" + Math.random().toString(36).slice(2, 8);
  if (pts.length === 0) {
    return `<div class="chart"><h3>${title}</h3><div class="sub">${sub}</div><svg viewBox="0 0 ${W} ${H}"><text class="empty" x="${W / 2}" y="${H / 2}" text-anchor="middle">아직 데이터가 없습니다</text></svg></div>`;
  }
  const max = Math.max(...pts.map((p) => p.v));
  const niceMax = max <= 0 ? 1 : niceCeil(max);
  const n = Math.max(runs.length - 1, 1);
  const x = (i) => L + (runs.length === 1 ? (W - L - R) / 2 : (i / n) * (W - L - R));
  const y = (v) => T + (1 - v / niceMax) * (H - T - B);
  const ticks = [0, niceMax / 2, niceMax];
  const path = pts.map((p, k) => `${k ? "L" : "M"}${x(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join("");
  const last = pts[pts.length - 1];
  chartData[id] = { pts, x, y, fmt, W, H, L, R, T, B };
  return `<div class="chart"><h3>${title}</h3><div class="sub">${sub}</div>
    <svg id="${id}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${title} 추이, 최근 값 ${fmt(last.v)}">
      ${ticks.map((t) => `<line class="${t === 0 ? "baseline" : "gridline"}" x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}"/><text class="tick" x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${fmtTick(t)}</text>`).join("")}
      <text class="tick" x="${x(0)}" y="${H - 4}" text-anchor="start">${runs.length > 1 ? fmtDate(runs[0].started).slice(5, 10) : ""}</text>
      <text class="tick" x="${x(runs.length - 1)}" y="${H - 4}" text-anchor="end">${fmtDate(runs[runs.length - 1].started).slice(5, 10)}</text>
      ${pts.length > 1 ? `<path class="line" d="${path}"/>` : ""}
      <circle class="dot" cx="${x(last.i)}" cy="${y(last.v)}" r="4"/>
      <text class="tick" x="${Math.min(x(last.i), W - R - 4)}" y="${y(last.v) - 9}" text-anchor="end" style="fill:var(--text);font-weight:600">${fmt(last.v)}</text>
      <line class="cross" data-cross x1="0" x2="0" y1="${T}" y2="${H - B}" visibility="hidden"/>
      <circle class="dot" data-hover r="5" visibility="hidden"/>
      <rect data-hit x="${L}" y="0" width="${W - L - R}" height="${H}" fill="transparent"/>
    </svg></div>`;
}
const chartData = {};
function niceCeil(v) { const p = 10 ** Math.floor(Math.log10(v)); const f = v / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p; }
function fmtTick(t) { return t >= 1000 ? `${(t / 1000).toFixed(t % 1000 ? 1 : 0)}k` : `${Math.round(t * 10) / 10}`; }
function bindCharts() {
  for (const [id, d] of Object.entries(chartData)) {
    const svg = document.getElementById(id);
    if (!svg) { delete chartData[id]; continue; }
    const hit = svg.querySelector("[data-hit]"), cross = svg.querySelector("[data-cross]"), dot = svg.querySelector("[data-hover]");
    hit.addEventListener("mousemove", (e) => {
      const box = svg.getBoundingClientRect();
      const vx = ((e.clientX - box.left) / box.width) * d.W;
      let best = d.pts[0];
      for (const p of d.pts) if (Math.abs(d.x(p.i) - vx) < Math.abs(d.x(best.i) - vx)) best = p;
      const cx = d.x(best.i), cy = d.y(best.v);
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", cx); dot.setAttribute("cy", cy); dot.setAttribute("visibility", "visible");
      const r = best.r;
      showTip(e, `<b>${d.fmt(best.v)}</b> · ${STATUS[r.status].icon} ${STATUS[r.status].ko}<br>${fmtDate(r.started)} · ${esc(r.commit?.short || "")}<br><span style="color:var(--text-3)">클릭하면 상세</span>`);
      hit.onclick = () => (location.hash = runUrl(r));
    });
    hit.style.cursor = "pointer";
    hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); hideTip(); });
  }
}

/* ───────────── 실행 상세 ───────────── */
async function renderRun(game, id) {
  const g = gameOf(game);
  const d = await loadRun(game, id);
  const runs = runsOf(game);
  const pos = runs.findIndex((r) => r.id === id);
  const prevMeta = runs[pos + 1];
  const newerMeta = runs[pos - 1];
  let prev = null;
  if (prevMeta) { try { prev = await loadRun(game, prevMeta.id); } catch { prev = null; } }
  const m = d.metrics || {};
  const metricRows = [
    ["오류", num(m.errors)], ["경고", num(m.warnings)],
    m.compile_warnings != null && ["컴파일 경고", num(m.compile_warnings)],
    m.tests_total != null && ["테스트", `${num(m.tests_total)}개 (실패 ${num(m.tests_failed)})`],
    m.fps_avg != null && ["평균 프레임", `${m.fps_avg}fps`], m.worst_frame_ms != null && ["최악 프레임", `${m.worst_frame_ms}ms`],
    m.memory_bytes != null && ["메모리", size(m.memory_bytes)], m.build_bytes != null && ["빌드 크기", size(m.build_bytes)],
    m.load_ms != null && ["로드", `${m.load_ms}ms`], m.monkey_actions != null && ["무작위 동작", `${m.monkey_actions}회`],
    m.cs_files != null && ["스크립트", `${num(m.cs_files)}개 · ${num(m.loc)}줄`], m.todos != null && ["TODO", num(m.todos)],
    m.repo_bytes != null && ["저장소 용량", size(m.repo_bytes)],
  ].filter(Boolean);

  let diffHtml = "";
  if (prev) {
    const prevIds = new Set((prev.issues || []).map((i) => i.id));
    const curIds = new Set((d.issues || []).map((i) => i.id));
    const added = (d.issues || []).filter((i) => !prevIds.has(i.id));
    const fixed = (prev.issues || []).filter((i) => !curIds.has(i.id));
    const li = (i) => `<li><span class="tag">${i.severity === "error" ? "오류" : "경고"}</span>${esc(i.message.split("\n")[0].slice(0, 140))}</li>`;
    diffHtml = `<h2>이전 실행과 비교 <span class="small muted">(${fmtDate(prev.started)} · ${esc(prev.commit?.short || "")})</span></h2>
      <div class="diff"><div class="diffbox"><h3>새로 생긴 문제 ${added.length}</h3>${added.length ? `<ul>${added.slice(0, 20).map(li).join("")}</ul>` : '<span class="muted">없음</span>'}</div>
      <div class="diffbox"><h3>해결된 문제 ${fixed.length}</h3>${fixed.length ? `<ul>${fixed.slice(0, 20).map(li).join("")}</ul>` : '<span class="muted">없음</span>'}</div></div>`;
    d._new = new Set(added.map((i) => i.id));
  }

  const commitLink = g.repo && d.commit?.sha ? `<a href="https://github.com/${esc(g.repo)}/commit/${esc(d.commit.sha)}" target="_blank" rel="noopener" class="mono">${esc(d.commit.short)}</a>` : esc(d.commit?.short || "");
  app.innerHTML = `
    <div class="crumb"><a href="#/">전체 게임</a> › <a href="#/game/${encodeURIComponent(game)}">${esc(g.name)}</a> › ${fmtDate(d.started)}</div>
    <div class="runhead"><h1>${esc(g.name)}</h1>${badge(d.status)}
      <span class="small muted">${prevMeta ? `<a href="${runUrl(prevMeta)}">‹ 이전 실행</a>` : ""} ${newerMeta ? ` · <a href="${runUrl(newerMeta)}">다음 실행 ›</a>` : ""}</span></div>
    <div class="kv"><span>커밋 <b>${commitLink}</b> ${esc(d.commit?.message || "")}${d.commit?.dirty ? " (커밋 안 된 변경 포함)" : ""}</span>
      <span>브랜치 <b>${esc(d.commit?.branch || "–")}</b></span><span>걸린 시간 <b>${dur(d.duration_s)}</b></span>
      <span>실행 위치 <b>${esc(HOST_KO[d.host] || d.host)}</b></span>
      ${d.engine?.editor_used ? `<span>에디터 <b>Unity ${esc(d.engine.editor_used)}</b></span>` : ""}</div>
    ${d.notes?.length ? `<div class="notes" style="margin-top:14px">${d.notes.map(esc).join("<br>")}</div>` : ""}
    <h2>지표</h2>
    <div class="tiles">${metricRows.map(([k, v]) => `<div class="tile"><div class="k">${k}</div><div class="v" style="font-size:20px">${v}</div></div>`).join("")}</div>
    <h2>검사 항목</h2>
    <div class="checks">${(d.checks || []).map((c) => `
      <details class="check" ${c.status === "fail" ? "open" : ""}>
        <summary>${badge(c.status)}<span class="nm">${esc(c.name)} <span class="tag">${CATEGORY_KO[c.category] || esc(c.category)}</span></span>
          <span class="sm">${esc(c.summary)}</span><span class="dur">${c.duration_s ? dur(c.duration_s) : ""}</span></summary>
        ${c.details?.length ? `<ul>${c.details.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      </details>`).join("")}</div>
    ${diffHtml}
    <h2>발견된 문제 ${d.issues?.length || 0}</h2>
    ${d.issues?.length ? d.issues.map((i) => `<div class="issue ${i.severity}">
        <div class="msg">${d._new?.has(i.id) ? '<span class="tag new">새로 생김</span>' : ""}<span class="tag">${i.severity === "error" ? "오류" : "경고"} · ${esc(i.source)}</span>${i.count > 1 ? `<span class="tag">×${i.count}</span>` : ""}${esc(i.message)}</div>
        ${i.context ? `<div class="ctx">${esc(i.context)}</div>` : ""}
        ${i.stack ? `<details><summary class="small muted">스택 / 위치</summary><pre>${esc(i.stack)}</pre></details>` : ""}
      </div>`).join("") : '<div class="empty-state">문제가 발견되지 않았습니다.</div>'}
    ${d.screenshots?.length ? `<h2>스크린샷</h2><div class="gallery">${d.screenshots.map((s) => `<figure data-src="${asset(game, id, s)}"><img loading="lazy" src="${asset(game, id, s)}" alt="${esc(s)}"><figcaption>${esc(s.replace(/^shots\//, ""))}</figcaption></figure>`).join("")}</div>` : ""}
    ${d.files?.length ? `<h2>로그·파일</h2><div class="files">${d.files.map((f) => `<a href="${asset(game, id, f)}" target="_blank" rel="noopener">${esc(f)}</a>`).join("")}</div>` : ""}`;
  app.querySelectorAll(".gallery figure").forEach((f) => f.addEventListener("click", () => openLightbox(f.dataset.src, f.querySelector("figcaption").textContent)));
}

function openLightbox(src, caption) {
  const lb = document.getElementById("lightbox");
  lb.querySelector("img").src = src;
  lb.querySelector("p").textContent = caption;
  lb.hidden = false;
}
document.getElementById("lightbox").addEventListener("click", (e) => (e.currentTarget.hidden = true));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.getElementById("lightbox").hidden = true; });

/* ───────────── 라우팅 ───────────── */
async function route() {
  hideTip();
  const parts = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  try {
    if (!INDEX) await loadIndex();
    if (parts[0] === "game" && parts[1]) renderGame(parts[1]);
    else if (parts[0] === "run" && parts[1] && parts[2]) await renderRun(parts[1], parts[2]);
    else renderHome();
    if (parts[0] !== "game" && parts[0] !== "run") return;
    scrollTo(0, 0);
  } catch (err) {
    app.innerHTML = `<div class="empty-state">${esc(err.message)}<br><span class="small">로컬에서는 <span class="mono">python qa.py serve</span> 로 여세요.</span></div>`;
  }
}
addEventListener("hashchange", route);
route();
