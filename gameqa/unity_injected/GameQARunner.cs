// Game QA 자동 실행기 — QA 도구(Game_QA)가 검사할 때만 Assets/__GameQA 에 잠깐 넣었다가 지웁니다.
// 게임 코드와 독립된 어셈블리(GameQA.Editor.asmdef)라서 게임 스크립트를 참조하지 않습니다.
//
//  스모크 플레이:  Unity -batchmode -projectPath P -executeMethod GameQA.GameQARunner.Smoke
//                  -gameqaOut <폴더> [-gameqaSeconds 45] [-gameqaShots 3] [-gameqaScenes "a.unity;b.unity"]
//  빌드 확인:      Unity -batchmode -projectPath P -executeMethod GameQA.GameQARunner.Build -gameqaOut <폴더>
//
// 플레이 모드에 들어가고 나올 때 도메인이 다시 로드되므로, 진행 상태는 Temp/GameQA/state.json 에 저장합니다.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace GameQA
{
    [InitializeOnLoad]
    public static class GameQARunner
    {
        const string StateDir = "Temp/GameQA";
        const string StatePath = StateDir + "/state.json";
        const string EmptyScene = "Assets/__GameQA/QA_Empty.unity";
        static readonly object LogLock = new object();
        static State state;
        static bool capturing;
        static float worstFrame;
        static int lastFrame = -1;
        static int unpauseCount;

        [Serializable]
        class SceneResult
        {
            public string scene;
            public bool entered;
            public float seconds;
            public int frames;
            public float fpsAvg;
            public float worstFrameMs;
            public long memoryBytes;
            public int errors;
            public int warnings;
            public string note = "";
            public int cameras = -1;        // 스크린샷 때 찍힌 카메라 수 (최대값, -1 = 안 찍음)
            public int blankShots;          // 거의 한 가지 색뿐인 스크린샷 수
            public List<string> screenshots = new List<string>();
        }

        [Serializable]
        class State
        {
            public bool active;
            public string outDir;
            public float seconds = 45f;
            public int shots = 3;
            public List<string> scenes = new List<string>();
            public int index;
            public string phase = "";      // entering / playing / exiting
            public double phaseStart;
            public int frameStart;
            public int shotsTaken;
            public int sceneErrors;
            public int sceneWarnings;
            public float worstFrame;
            public int cameras = -1;
            public int blankShots;
            public List<SceneResult> results = new List<SceneResult>();
        }

        static GameQARunner()
        {
            state = Load();
            if (state == null || !state.active) return;
            Application.logMessageReceivedThreaded += OnLog;
            EditorApplication.update += Tick;
        }

        // ───────────────────────── 스모크 플레이 ─────────────────────────
        public static void Smoke()
        {
            var outDir = Arg("-gameqaOut", Path.GetFullPath(StateDir + "/out"));
            Directory.CreateDirectory(outDir);
            if (EditorUtility.scriptCompilationFailed)
            {
                File.WriteAllText(Path.Combine(outDir, "smoke.json"), "{\"compileFailed\":true}");
                EditorApplication.Exit(2);
                return;
            }
            state = new State
            {
                active = true,
                outDir = outDir,
                seconds = ParseF(Arg("-gameqaSeconds", "45"), 45f),
                shots = (int)ParseF(Arg("-gameqaShots", "3"), 3f),
                scenes = ResolveScenes(Arg("-gameqaScenes", "")),
            };
            File.WriteAllText(Path.Combine(outDir, "log.jsonl"), "");
            Save();
            Application.logMessageReceivedThreaded -= OnLog;
            Application.logMessageReceivedThreaded += OnLog;
            EditorApplication.update -= Tick;
            EditorApplication.update += Tick;
            StartScene();
        }

        static List<string> ResolveScenes(string arg)
        {
            var list = arg.Split(new[] { ';' }, StringSplitOptions.RemoveEmptyEntries).Select(s => s.Trim()).ToList();
            if (list.Count == 0)
                list = EditorBuildSettings.scenes.Where(s => s.enabled && File.Exists(s.path)).Select(s => s.path).ToList();
            if (list.Count == 0)
                list.Add("");   // 씬이 없는 프로젝트(코드로 월드를 만드는 게임)는 빈 씬에서 플레이
            return list;
        }

        static void StartScene()
        {
            if (state.index >= state.scenes.Count) { Finish(); return; }
            string path = state.scenes[state.index];
            try
            {
                if (string.IsNullOrEmpty(path) || path == "<empty>")
                {
                    var s = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                    EditorSceneManager.SaveScene(s, EmptyScene);
                }
                else EditorSceneManager.OpenScene(path, OpenSceneMode.Single);
            }
            catch (Exception e)
            {
                state.results.Add(new SceneResult { scene = path, note = "씬 열기 실패: " + e.Message });
                state.index++;
                Save();
                StartScene();
                return;
            }
            state.phase = "entering";
            state.phaseStart = EditorApplication.timeSinceStartup;
            state.shotsTaken = 0;
            state.cameras = -1;
            state.blankShots = 0;
            state.sceneErrors = state.sceneWarnings = 0;
            Save();
            WriteLog("QA", "Log", "씬 시작: " + SceneLabel(path), "");
            EditorApplication.EnterPlaymode();
        }

        static void Tick()
        {
            if (state == null || !state.active) return;
            double elapsed = EditorApplication.timeSinceStartup - state.phaseStart;
            switch (state.phase)
            {
                case "entering":
                    if (EditorApplication.isPlaying)
                    {
                        state.phase = "playing";
                        state.phaseStart = EditorApplication.timeSinceStartup;
                        state.frameStart = Time.frameCount;
                        state.worstFrame = 0;
                        worstFrame = 0;
                        Save();
                    }
                    else if (elapsed > 180)
                    {
                        state.results.Add(new SceneResult { scene = state.scenes[state.index], note = "플레이 모드에 들어가지 못함(180초 초과)" });
                        Next();
                    }
                    break;

                case "playing":
                    if (!EditorApplication.isPlaying)
                    {
                        // 게임 코드가 플레이를 멈췄거나 예외로 중단됨
                        Record(elapsed, "플레이 모드가 예정보다 일찍 끝남");
                        Next();
                        break;
                    }
                    if (EditorApplication.isPaused)
                    {
                        // 콘솔 'Error Pause' 가 켜져 있으면 예외 한 번에 플레이가 멈춰 0프레임으로 끝난다 → 풀고 계속 진행
                        if (unpauseCount++ < 3)
                            WriteLog("QA", "Log", "플레이가 일시정지되어 재개함 (frame " + Time.frameCount + ")", "");
                        EditorApplication.isPaused = false;
                    }
                    if (Time.frameCount != lastFrame)
                    {
                        lastFrame = Time.frameCount;
                        if (Time.frameCount - state.frameStart > 5) worstFrame = Mathf.Max(worstFrame, Time.unscaledDeltaTime);
                    }
                    if (state.shots > 0 && state.shotsTaken < state.shots)
                    {
                        double due = state.seconds * (state.shotsTaken + 1) / (state.shots + 1);
                        if (elapsed >= due) TakeShot();
                    }
                    if (elapsed >= state.seconds)
                    {
                        Record(elapsed, "");
                        state.phase = "exiting";
                        state.phaseStart = EditorApplication.timeSinceStartup;
                        Save();
                        EditorApplication.ExitPlaymode();
                    }
                    break;

                case "exiting":
                    if (!EditorApplication.isPlaying && !EditorApplication.isPlayingOrWillChangePlaymode)
                        Next();
                    else if (elapsed > 120) { WriteLog("QA", "Error", "플레이 모드를 끝내지 못함(120초 초과)", ""); Finish(); }
                    break;
            }
        }

        static void Record(double elapsed, string note)
        {
            int frames = Time.frameCount - state.frameStart;
            var r = new SceneResult
            {
                scene = state.scenes[state.index],
                entered = true,
                seconds = (float)elapsed,
                frames = frames,
                fpsAvg = elapsed > 0 ? (float)(frames / elapsed) : 0,
                worstFrameMs = Mathf.Max(worstFrame, state.worstFrame) * 1000f,
                memoryBytes = UnityEngine.Profiling.Profiler.GetTotalAllocatedMemoryLong(),
                errors = state.sceneErrors,
                warnings = state.sceneWarnings,
                note = note,
                cameras = state.cameras,
                blankShots = state.blankShots,
            };
            for (int i = 0; i < state.shotsTaken; i++) r.screenshots.Add(ShotName(i));
            state.results.Add(r);
            Save();
        }

        static void Next()
        {
            state.index++;
            state.phase = "";
            Save();
            StartScene();
        }

        static void Finish()
        {
            var sb = new StringBuilder();
            sb.Append("{\"scenes\":[");
            for (int i = 0; i < state.results.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(JsonUtility.ToJson(state.results[i]));
            }
            sb.Append("],\"unity\":\"").Append(Application.unityVersion).Append("\"}");
            File.WriteAllText(Path.Combine(state.outDir, "smoke.json"), sb.ToString());
            state.active = false;
            Save();
            EditorApplication.update -= Tick;
            Application.logMessageReceivedThreaded -= OnLog;
            EditorApplication.Exit(0);
        }

        // ───────────────────────── 스크린샷 ─────────────────────────
        static string ShotName(int i) => $"scene{state.index + 1}_{i + 1}.jpg";

        static void TakeShot()
        {
            string file = Path.Combine(state.outDir, ShotName(state.shotsTaken));
            state.shotsTaken++;
            Save();
            capturing = true;
            var restore = new List<(Canvas c, RenderMode mode, Camera cam, float dist)>();
            RenderTexture rt = null;
            try
            {
                const int w = 1280, h = 720;
                rt = RenderTexture.GetTemporary(w, h, 24, RenderTextureFormat.ARGB32);
                var cams = Camera.allCameras.Where(c => c.enabled && c.targetTexture == null && !IsOverlayCamera(c))
                                            .OrderBy(c => c.depth).ToList();
                var top = cams.LastOrDefault();
                if (top != null)
                {
                    // Screen Space Overlay UI 는 카메라 렌더에 안 나오므로 잠시 카메라 공간으로 옮긴다
                    foreach (var c in UnityEngine.Object.FindObjectsByType<Canvas>(FindObjectsSortMode.None))
                    {
                        if (!c.isRootCanvas || c.renderMode != RenderMode.ScreenSpaceOverlay) continue;
                        restore.Add((c, c.renderMode, c.worldCamera, c.planeDistance));
                        c.renderMode = RenderMode.ScreenSpaceCamera;
                        c.worldCamera = top;
                        c.planeDistance = top.nearClipPlane + 0.05f;
                    }
                    Canvas.ForceUpdateCanvases();
                }
                var prevActive = RenderTexture.active;
                RenderTexture.active = rt;
                GL.Clear(true, true, Color.black);
                RenderTexture.active = prevActive;
                foreach (var cam in cams)
                {
                    var prev = cam.targetTexture;
                    cam.targetTexture = rt;
                    cam.Render();
                    cam.targetTexture = prev;
                }
                RenderTexture.active = rt;
                var tex = new Texture2D(w, h, TextureFormat.RGB24, false);
                tex.ReadPixels(new Rect(0, 0, w, h), 0, 0);
                tex.Apply();
                RenderTexture.active = prevActive;
                bool blank = IsBlank(tex);
                state.cameras = Mathf.Max(state.cameras, cams.Count);
                if (blank) state.blankShots++;
                Save();
                // PNG(장당 1MB 넘음) 대신 JPG 로 저장해 저장소가 커지는 것을 막는다
                File.WriteAllBytes(file, tex.EncodeToJPG(80));
                UnityEngine.Object.DestroyImmediate(tex);
                WriteLog("QA", "Log", "스크린샷 " + Path.GetFileName(file) + " (카메라 " + cams.Count + "대)", "");
            }
            catch (Exception e)
            {
                WriteLog("QA", "Warning", "스크린샷 실패: " + e.Message, "");
            }
            finally
            {
                foreach (var r in restore)
                {
                    if (r.c == null) continue;
                    r.c.renderMode = r.mode;
                    r.c.worldCamera = r.cam;
                    r.c.planeDistance = r.dist;
                }
                if (rt != null) RenderTexture.ReleaseTemporary(rt);
                capturing = false;
            }
        }

        // 화면 전체가 거의 한 가지 색이면(검은 화면 등) true: 격자로 뽑은 픽셀 밝기의 표준편차로 판단
        static bool IsBlank(Texture2D tex)
        {
            const int gx = 64, gy = 36;
            double sum = 0, sq = 0;
            int n = 0;
            for (int y = 0; y < gy; y++)
                for (int x = 0; x < gx; x++)
                {
                    var c = tex.GetPixel(x * tex.width / gx, y * tex.height / gy);
                    double l = 0.299 * c.r + 0.587 * c.g + 0.114 * c.b;
                    sum += l; sq += l * l; n++;
                }
            double mean = sum / n;
            return Math.Sqrt(Math.Max(0, sq / n - mean * mean)) < 0.02;
        }

        static bool IsOverlayCamera(Camera c)
        {
            // URP 참조 없이 UniversalAdditionalCameraData.renderType == Overlay 확인
            foreach (var comp in c.GetComponents<Component>())
            {
                if (comp == null || comp.GetType().Name != "UniversalAdditionalCameraData") continue;
                var p = comp.GetType().GetProperty("renderType");
                return p != null && p.GetValue(comp)?.ToString() == "Overlay";
            }
            return false;
        }

        // ───────────────────────── 로그 수집 ─────────────────────────
        static void OnLog(string message, string stack, LogType type)
        {
            if (state == null || !state.active) return;
            if (type == LogType.Log) return;
            bool playing = state.phase == "playing";
            if (playing && !IsEditorNoise(stack))
            {
                if (type == LogType.Warning) state.sceneWarnings++;
                else state.sceneErrors++;
            }
            string tag = capturing ? "capture" : (playing ? "play" : (state.phase == "" ? "editor" : state.phase));
            WriteLog(tag, type.ToString(), message, stack);
        }

        // 게임 코드와 무관한 에디터 내부 예외 (Python 쪽 DEFAULT_IGNORE_STACK 과 맞춤)
        static bool IsEditorNoise(string stack) => !string.IsNullOrEmpty(stack) && stack.Contains("UnityEditor.Search.");

        static void WriteLog(string phase, string type, string message, string stack)
        {
            if (state == null || string.IsNullOrEmpty(state.outDir)) return;
            string scene = state.index < state.scenes.Count ? SceneLabel(state.scenes[state.index]) : "";
            double t = state.phase == "playing" ? EditorApplication.timeSinceStartup - state.phaseStart : 0;
            string line = "{\"phase\":\"" + Esc(phase) + "\",\"type\":\"" + Esc(type) + "\",\"scene\":\"" + Esc(scene) +
                          "\",\"t\":" + t.ToString("0.0", CultureInfo.InvariantCulture) +
                          ",\"message\":\"" + Esc(message) + "\",\"stack\":\"" + Esc(stack) + "\"}\n";
            lock (LogLock)
            {
                try { File.AppendAllText(Path.Combine(state.outDir, "log.jsonl"), line); } catch { /* 로그 실패는 무시 */ }
            }
        }

        static string SceneLabel(string path) => string.IsNullOrEmpty(path) ? "(빈 씬)" : Path.GetFileNameWithoutExtension(path);

        static string Esc(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            var sb = new StringBuilder(s.Length + 16);
            foreach (char ch in s)
            {
                switch (ch)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (ch < 0x20) sb.Append(' ');
                        else sb.Append(ch);
                        break;
                }
            }
            return sb.ToString();
        }

        // ───────────────────────── 빌드 확인 ─────────────────────────
        public static void Build()
        {
            var outDir = Arg("-gameqaOut", Path.GetFullPath(StateDir + "/out"));
            Directory.CreateDirectory(outDir);
            var scenes = ResolveScenes(Arg("-gameqaScenes", ""));
            for (int i = 0; i < scenes.Count; i++)
            {
                if (!string.IsNullOrEmpty(scenes[i])) continue;
                var s = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                EditorSceneManager.SaveScene(s, EmptyScene);
                scenes[i] = EmptyScene;
            }
            var target = Application.platform == RuntimePlatform.OSXEditor ? BuildTarget.StandaloneOSX
                       : Application.platform == RuntimePlatform.LinuxEditor ? BuildTarget.StandaloneLinux64
                       : BuildTarget.StandaloneWindows64;
            string exe = target == BuildTarget.StandaloneWindows64 ? "Game.exe" : target == BuildTarget.StandaloneOSX ? "Game.app" : "Game";
            string location = Path.GetFullPath("Temp/GameQABuild/" + exe);
            var started = DateTime.Now;
            BuildReport report;
            try
            {
                report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
                {
                    scenes = scenes.ToArray(),
                    locationPathName = location,
                    target = target,
                    options = BuildOptions.None,
                });
            }
            catch (Exception e)
            {
                File.WriteAllText(Path.Combine(outDir, "build.json"),
                    "{\"result\":\"Exception\",\"messages\":[\"" + Esc(e.ToString()) + "\"]}");
                EditorApplication.Exit(1);
                return;
            }
            var msgs = report.steps.SelectMany(s => s.messages)
                             .Where(m => m.type == LogType.Error || m.type == LogType.Exception)
                             .Select(m => "\"" + Esc(m.content) + "\"").Take(50);
            var sb = new StringBuilder();
            sb.Append("{\"result\":\"").Append(report.summary.result)
              .Append("\",\"target\":\"").Append(target)
              .Append("\",\"errors\":").Append(report.summary.totalErrors)
              .Append(",\"warnings\":").Append(report.summary.totalWarnings)
              .Append(",\"size\":").Append(report.summary.totalSize)
              .Append(",\"seconds\":").Append(((DateTime.Now - started).TotalSeconds).ToString("0", CultureInfo.InvariantCulture))
              .Append(",\"messages\":[").Append(string.Join(",", msgs)).Append("]}");
            File.WriteAllText(Path.Combine(outDir, "build.json"), sb.ToString());
            try { Directory.Delete(Path.GetFullPath("Temp/GameQABuild"), true); } catch { /* 다음 실행 때 덮어씀 */ }
            EditorApplication.Exit(report.summary.result == BuildResult.Succeeded ? 0 : 1);
        }

        // ───────────────────────── 공통 ─────────────────────────
        static string Arg(string name, string fallback)
        {
            var a = Environment.GetCommandLineArgs();
            for (int i = 0; i < a.Length - 1; i++)
                if (string.Equals(a[i], name, StringComparison.OrdinalIgnoreCase)) return a[i + 1];
            return fallback;
        }

        static float ParseF(string s, float fallback) =>
            float.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out var v) ? v : fallback;

        static State Load()
        {
            try { return File.Exists(StatePath) ? JsonUtility.FromJson<State>(File.ReadAllText(StatePath)) : null; }
            catch { return null; }
        }

        static void Save()
        {
            Directory.CreateDirectory(StateDir);
            state.worstFrame = Mathf.Max(state.worstFrame, worstFrame);
            File.WriteAllText(StatePath, JsonUtility.ToJson(state));
        }
    }
}
