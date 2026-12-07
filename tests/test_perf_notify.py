"""성능 비교(perf)와 실패 알림(notify) 테스트 — 네트워크·Unity 없이."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gameqa import notify, perf, report

MB = 1024 * 1024


def metrics(fps=100.0, mem=300 * MB, worst=80):
    return {"fps_avg": fps, "memory_bytes": mem, "worst_frame_ms": worst}


class CompareTests(unittest.TestCase):
    def test_small_changes_are_noise(self):
        self.assertEqual(perf.compare(metrics(fps=85, mem=330 * MB, worst=150), metrics()), [])

    def test_big_fps_drop_is_reported(self):
        out = perf.compare(metrics(fps=60), metrics(fps=100))
        self.assertEqual(len(out), 1)
        self.assertIn("fps", out[0])

    def test_fps_drop_needs_absolute_change_too(self):
        # 8fps → 5fps 는 비율로는 크지만 절대값이 작아 소음으로 본다
        self.assertEqual(perf.compare(metrics(fps=5), metrics(fps=8)), [])

    def test_fps_increase_is_fine(self):
        self.assertEqual(perf.compare(metrics(fps=400), metrics(fps=100)), [])

    def test_memory_growth_is_reported(self):
        out = perf.compare(metrics(mem=600 * MB), metrics(mem=300 * MB))
        self.assertTrue(any("메모리" in x for x in out))

    def test_small_memory_growth_on_small_game_is_ignored(self):
        # 100MB → 140MB (+40%) 는 비율은 넘지만 100MB 미만 증가라 무시
        self.assertEqual(perf.compare(metrics(mem=140 * MB), metrics(mem=100 * MB)), [])

    def test_worst_frame_spike_is_reported(self):
        out = perf.compare(metrics(worst=900), metrics(worst=150))
        self.assertTrue(any("최악 프레임" in x for x in out))

    def test_short_worst_frame_is_ignored(self):
        self.assertEqual(perf.compare(metrics(worst=150), metrics(worst=40)), [])


class PerfCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gameqa-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(report, "RESULTS", self.tmp / "results")
        p.start()
        self.addCleanup(p.stop)
        self.game = {"id": "demo", "type": "unity"}

    def save_run(self, rid, m, host="windows-pc", editor="6000.3.11f1", status="pass"):
        d = self.tmp / "results" / "demo" / rid
        d.mkdir(parents=True)
        (d / "result.json").write_text(json.dumps({
            "id": rid, "game": "demo", "status": status, "started": f"2026-01-0{rid[-1]}T00:00:00+09:00",
            "host": host, "engine": {"editor_used": editor}, "metrics": m, "commit": {"short": "abc"}}),
            encoding="utf-8")

    def new_report(self, rid, m, host="windows-pc", editor="6000.3.11f1"):
        rep = report.RunReport(self.game, rid)
        rep.data.update(started=f"2026-01-0{rid[-1]}T00:00:00+09:00", host=host)
        rep.data["engine"]["editor_used"] = editor
        rep.data["metrics"].update(m)
        return rep

    def perf_check(self, rep):
        perf.run_perf_check(rep)
        d = rep.finish()
        return next((c for c in d["checks"] if c["id"] == "perf.compare"), None)

    def test_regression_against_previous_run_warns(self):
        self.save_run("run1", metrics(fps=100))
        c = self.perf_check(self.new_report("run2", metrics(fps=50)))
        self.assertEqual(c["status"], "warn")

    def test_no_previous_run_skips(self):
        c = self.perf_check(self.new_report("run2", metrics()))
        self.assertEqual(c["status"], "skip")

    def test_other_host_or_editor_is_not_compared(self):
        self.save_run("run1", metrics(fps=300), host="github-actions")
        self.save_run("run2", metrics(fps=300), editor="6000.0.54f1")
        c = self.perf_check(self.new_report("run3", metrics(fps=50)))
        self.assertEqual(c["status"], "skip")

    def test_compares_with_latest_previous_run_only(self):
        self.save_run("run1", metrics(fps=300))
        self.save_run("run2", metrics(fps=60))
        c = self.perf_check(self.new_report("run3", metrics(fps=55)))
        self.assertEqual(c["status"], "pass")
        self.assertIn("run2", " ".join(c["details"]))

    def test_errored_previous_run_is_skipped(self):
        self.save_run("run1", metrics(fps=60))
        self.save_run("run2", metrics(fps=300), status="error")
        c = self.perf_check(self.new_report("run3", metrics(fps=55)))
        self.assertEqual(c["status"], "pass")

    def test_web_game_without_fps_has_no_perf_check(self):
        rep = report.RunReport({"id": "web", "type": "web"}, "run1")
        self.assertIsNone(self.perf_check(rep))


def run(game, rid, status, day):
    return {"game": game, "id": rid, "status": status, "started": f"2026-01-{day:02d}T00:00:00+09:00",
            "commit": {"short": "abc1234", "message": "커밋"}}


def index(*runs):
    return {"games": [{"id": "racing", "name": "Racing"}, {"id": "vampire", "name": "코어 오버클럭"}],
            "runs": list(runs)}


def issue(number, game, last_run):
    return {"number": number, "body": notify.marker(game, last_run) + "\n본문"}


class NotifyPlanTests(unittest.TestCase):
    def test_new_failure_opens_issue(self):
        acts = notify.plan(index(run("racing", "r2", "fail", 2), run("racing", "r1", "pass", 1)), [])
        self.assertEqual([(a["action"], a["game"]) for a in acts], [("open", "racing")])

    def test_only_latest_run_matters(self):
        acts = notify.plan(index(run("racing", "r1", "fail", 1), run("racing", "r2", "pass", 2)), [])
        self.assertEqual(acts, [])

    def test_runner_error_also_alerts(self):
        acts = notify.plan(index(run("racing", "r1", "error", 1)), [])
        self.assertEqual(acts[0]["action"], "open")

    def test_warn_does_not_alert(self):
        self.assertEqual(notify.plan(index(run("racing", "r1", "warn", 1)), []), [])

    def test_same_failure_is_not_repeated(self):
        acts = notify.plan(index(run("racing", "r2", "fail", 2)), [issue(7, "racing", "r2")])
        self.assertEqual(acts, [])

    def test_new_failing_run_comments_on_open_issue(self):
        acts = notify.plan(index(run("racing", "r3", "fail", 3)), [issue(7, "racing", "r2")])
        self.assertEqual([(a["action"], a["issue"]) for a in acts], [("comment", 7)])

    def test_recovery_closes_issue(self):
        acts = notify.plan(index(run("racing", "r3", "warn", 3)), [issue(7, "racing", "r2")])
        self.assertEqual([(a["action"], a["issue"]) for a in acts], [("close", 7)])

    def test_unrelated_issues_are_ignored(self):
        acts = notify.plan(index(run("racing", "r1", "pass", 1)), [{"number": 3, "body": "사람이 쓴 이슈"}])
        self.assertEqual(acts, [])

    def test_disabled_game_is_ignored(self):
        idx = index(run("old_game", "r1", "fail", 1))
        self.assertEqual(notify.plan(idx, []), [])


class NotifyExecuteTests(unittest.TestCase):
    def test_execute_makes_expected_api_calls(self):
        gh = mock.Mock()
        gh.body.return_value = notify.marker("vampire", "v1") + "\n본문"
        result = {"checks": [{"name": "스모크 플레이", "status": "fail", "summary": "플레이 중 오류 1건"}],
                  "issues": [{"severity": "error", "message": "NullReferenceException: x\n  at y", "count": 3}]}
        acts = notify.plan(
            index(run("racing", "r2", "fail", 2), run("vampire", "v2", "fail", 2)),
            [issue(9, "vampire", "v1")])
        done = notify.execute(acts, "BSH0401/Game_QA", gh, lambda g, r: result)
        self.assertEqual(len(done), 2)
        calls = [(c.args[0], c.args[1]) for c in gh.call.call_args_list]
        self.assertIn(("POST", "/issues"), calls)
        self.assertIn(("POST", "/issues/9/comments"), calls)
        self.assertIn(("PATCH", "/issues/9"), calls)
        opened = next(c.args[2] for c in gh.call.call_args_list if c.args[1] == "/issues")
        self.assertEqual(opened["labels"], [notify.LABEL])
        self.assertIn("NullReferenceException", opened["body"])
        self.assertIn("https://bsh0401.github.io/Game_QA/#/run/racing/r2", opened["body"])
        self.assertEqual(notify.parse_marker(opened["body"]), ("racing", "r2"))
        patched = next(c.args[2] for c in gh.call.call_args_list if c.args[:2] == ("PATCH", "/issues/9"))
        self.assertEqual(notify.parse_marker(patched["body"]), ("vampire", "v2"))

    def test_dry_run_makes_no_calls(self):
        acts = notify.plan(index(run("racing", "r1", "fail", 1)), [])
        done = notify.execute(acts, "BSH0401/Game_QA", None, lambda g, r: None)
        self.assertEqual(len(done), 1)

    def test_close_marks_issue_completed(self):
        gh = mock.Mock()
        acts = notify.plan(index(run("racing", "r3", "pass", 3)), [issue(7, "racing", "r2")])
        notify.execute(acts, "BSH0401/Game_QA", gh, lambda g, r: None)
        patch = next(c.args[2] for c in gh.call.call_args_list if c.args[0] == "PATCH")
        self.assertEqual(patch["state"], "closed")


if __name__ == "__main__":
    unittest.main()
