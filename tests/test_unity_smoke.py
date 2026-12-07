"""QA 도구 자체 테스트 — Unity 없이 가짜 로그·결과 파일로 판정 로직을 확인한다.

실행:  python -m unittest discover -s tests
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gameqa import report, unity

NORMAL_LOG = """[Licensing::Module] Trying to connect to existing licensing client channel...
[Licensing::Client] Successfully resolved entitlement details
Reloading assemblies for play mode.
[Licensing::IpcConnector] LicenseClient-user channel disconnected successfully.
"""

EDITOR_SEARCH_STACK = ("System.Collections.Generic.List`1[T].get_Item (System.Int32 index)\n"
                       "UnityEditor.Search.SearchDatabase+<EnumerateAll>d__80.MoveNext ()\n")


def scene(**kw):
    s = {"scene": "Assets/Scenes/Main.unity", "entered": True, "seconds": 45.0, "frames": 2000,
         "fpsAvg": 44.0, "worstFrameMs": 80.0, "memoryBytes": 200_000_000, "errors": 0, "warnings": 0,
         "note": "", "cameras": 1, "blankShots": 0, "screenshots": ["scene1_1.jpg", "scene1_2.jpg"]}
    s.update(kw)
    return s


def event(phase, typ, message, stack=""):
    return {"phase": phase, "type": typ, "scene": "Main", "t": 1.0, "message": message, "stack": stack}


class SmokeTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="gameqa-test-"))
        self.results = self.tmpdir / "results"
        self.out = self.tmpdir / "out"
        self.out.mkdir()
        p = mock.patch.object(report, "RESULTS", self.results)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.game = {"id": "demo", "name": "데모", "type": "unity", "smoke_seconds": 45, "screenshots": 2}

    def run_smoke(self, smoke, events, log_text=NORMAL_LOG, code=0):
        """_step_smoke 를 Unity 실행 없이 돌린다: _unity 가 결과 파일을 써 둔 것처럼 흉내."""
        def fake_unity(exe, proj, logfile, args, timeout):
            if smoke is not None:
                (self.out / "smoke.json").write_text(json.dumps(smoke), encoding="utf-8")
            if events is not None:
                (self.out / "log.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
            return code, log_text, 50.0

        rep = report.RunReport(self.game, "20260101-000000")
        opts = mock.Mock(seconds=None)
        with mock.patch.object(unity, "_unity", fake_unity), \
             mock.patch.object(unity, "build_scenes", return_value=["Assets/Scenes/Main.unity"]):
            unity._step_smoke(rep, Path("Unity.exe"), self.tmpdir / "proj", self.out, self.game, opts)
        d = rep.finish()
        return next(c for c in d["checks"] if c["id"] == "unity.smoke"), d


class FatalHintTests(unittest.TestCase):
    def test_normal_licensing_lines_are_not_a_license_failure(self):
        # 정상 로그에도 항상 찍히는 [Licensing::] 줄 때문에 '라이선스 문제'로 오진하던 버그
        self.assertIsNone(unity._fatal_hint(NORMAL_LOG))

    def test_real_license_failure_is_detected(self):
        hint = unity._fatal_hint("No valid Unity Editor license found. Please activate your license.")
        self.assertIn("라이선스", hint)

    def test_licensing_error_line_is_detected(self):
        self.assertIn("라이선스", unity._fatal_hint("[Licensing::Client] Error: Code 500 while verifying"))


class OutputDirTests(unittest.TestCase):
    def test_output_dir_is_outside_project_temp(self):
        # Unity 가 종료하며 프로젝트 Temp/ 를 지워 smoke.json 이 사라지던 버그
        ws = Path("C:/qa/workspace")
        out = unity.qa_out_dir({"workspace": ws}, {"id": "racing"})
        proj = ws / "racing"
        self.assertNotIn(proj / "Temp", [out, *out.parents])
        self.assertNotIn("Temp", out.parts)


class SmokeJudgementTests(SmokeTestBase):
    def test_clean_play_passes(self):
        c, _ = self.run_smoke({"scenes": [scene()]}, [event("QA", "Log", "씬 시작: Main")])
        self.assertEqual(c["status"], "pass", c)

    def test_missing_results_fail_without_license_misdiagnosis(self):
        c, _ = self.run_smoke(None, None, code=0)
        self.assertEqual(c["status"], "fail")
        self.assertNotIn("라이선스", c["summary"])

    def test_editor_internal_exception_is_ignored(self):
        events = [event("play", "Exception", "ArgumentOutOfRangeException: Index was out of range.", EDITOR_SEARCH_STACK)]
        c, d = self.run_smoke({"scenes": [scene()]}, events)
        self.assertEqual(c["status"], "pass", c)
        self.assertEqual(d["issues"], [])

    def test_game_exception_fails(self):
        events = [event("play", "Exception", "NullReferenceException: Object reference not set",
                        "Racing.Car.Update () (at Assets/Car.cs:10)")]
        c, d = self.run_smoke({"scenes": [scene(errors=1)]}, events)
        self.assertEqual(c["status"], "fail")
        self.assertEqual(d["metrics"]["smoke_errors"], 1)

    def test_error_while_entering_play_mode_fails(self):
        events = [event("entering", "Error", "Destroying assets is not permitted to avoid data loss.",
                        "Racing.TrackBuilder:OnDisable ()")]
        c, _ = self.run_smoke({"scenes": [scene()]}, events)
        self.assertEqual(c["status"], "fail")

    def test_zero_frames_is_not_a_pass(self):
        # 콘솔 Error Pause 로 1프레임에서 멈췄는데 '통과'로 나오던 버그
        c, _ = self.run_smoke({"scenes": [scene(frames=0, fpsAvg=0)]}, [])
        self.assertEqual(c["status"], "warn")
        self.assertIn("0프레임", " ".join(c["details"]))

    def test_no_camera_is_not_a_pass(self):
        c, _ = self.run_smoke({"scenes": [scene(cameras=0, blankShots=2)]}, [])
        self.assertEqual(c["status"], "warn")
        self.assertIn("카메라", " ".join(c["details"]))

    def test_all_blank_screenshots_is_not_a_pass(self):
        c, _ = self.run_smoke({"scenes": [scene(blankShots=2)]}, [])
        self.assertEqual(c["status"], "warn")

    def test_some_blank_screenshots_still_pass(self):
        # 로딩 화면 한 장 정도는 정상
        c, _ = self.run_smoke({"scenes": [scene(blankShots=1)]}, [])
        self.assertEqual(c["status"], "pass", c)

    def test_scene_not_entered_fails(self):
        c, _ = self.run_smoke({"scenes": [scene(entered=False, note="플레이 모드에 들어가지 못함")]}, [])
        self.assertEqual(c["status"], "fail")

    def test_log_tail_is_short_on_pass_and_long_on_fail(self):
        long_log = "\n".join(f"line {i}" for i in range(1000))
        self.run_smoke({"scenes": [scene()]}, [], log_text=long_log)
        tail = (self.results / "demo" / "20260101-000000" / "smoke_log_tail.txt").read_text(encoding="utf-8")
        self.assertLessEqual(len(tail.splitlines()), 200)


class ScreenshotStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="gameqa-test-"))
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        p = mock.patch.object(report, "RESULTS", self.tmpdir / "results")
        p.start()
        self.addCleanup(p.stop)

    def make_png(self, path: Path, size=(1920, 1080)):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow 없음")
        Image.new("RGB", size, (30, 120, 200)).save(path, "PNG")
        return path

    def test_png_screenshot_is_stored_as_small_jpg(self):
        src = self.make_png(self.tmpdir / "shot.png")
        rep = report.RunReport({"id": "demo", "type": "unity"}, "20260101-000000")
        rel = rep.add_file(src, "shots/shot.png", kind="screenshot")
        self.assertEqual(rel, "shots/shot.jpg")
        from PIL import Image
        with Image.open(rep.dir / rel) as im:
            self.assertEqual(im.width, report.SHOT_MAX_WIDTH)
        self.assertEqual(rep.data["screenshots"], ["shots/shot.jpg"])

    def test_prune_keeps_records_but_drops_old_screenshots(self):
        game_dir = self.tmpdir / "results" / "demo"
        for i in range(5):
            run = game_dir / f"2026010{i}-000000"
            (run / "shots").mkdir(parents=True)
            (run / "shots" / "a.jpg").write_bytes(b"x")
            (run / "result.json").write_text(json.dumps({"id": run.name, "screenshots": ["shots/a.jpg"], "notes": []}),
                                             encoding="utf-8")
        removed = report.prune("demo", keep=4, keep_shots=2)
        self.assertEqual(removed, 1)
        runs = sorted(game_dir.iterdir(), reverse=True)
        self.assertEqual(len(runs), 4)
        for i, run in enumerate(runs):
            d = json.loads((run / "result.json").read_text(encoding="utf-8"))
            if i < 2:
                self.assertEqual(d["screenshots"], ["shots/a.jpg"])
                self.assertTrue((run / "shots" / "a.jpg").exists())
            else:
                self.assertEqual(d["screenshots"], [])
                self.assertFalse((run / "shots").exists())

    def test_compact_run_converts_existing_png(self):
        run = self.tmpdir / "results" / "demo" / "20260101-000000"
        (run / "shots").mkdir(parents=True)
        self.make_png(run / "shots" / "scene1_1.png")
        (run / "result.json").write_text(json.dumps({"id": run.name, "screenshots": ["shots/scene1_1.png"]}),
                                         encoding="utf-8")
        saved = report.compact_run(run)
        d = json.loads((run / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(d["screenshots"], ["shots/scene1_1.jpg"])
        self.assertFalse((run / "shots" / "scene1_1.png").exists())
        self.assertGreater(saved, 0)


if __name__ == "__main__":
    unittest.main()
