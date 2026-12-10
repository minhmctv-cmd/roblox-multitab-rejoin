#!/usr/bin/env python3
"""Unit & integration tests cho roblox_rejoin.py (dùng mock shell, không gọi su/rish/adb thật)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))

import roblox_rejoin as rr  # noqa: E402


class FakeBackend(rr.ShellBackend):
    """Backend giả lập ghi lại toàn bộ lệnh nhận được và trả kết quả theo kịch bản."""

    def __init__(self, handler) -> None:
        super().__init__("su", ["mock-su", "-c"])
        self.handler = handler
        self.commands: list[str] = []

    def run(self, command: str, timeout: int = 20) -> rr.CmdResult:
        self.commands.append(command)
        return self.handler(command)


class TestParsingAndConfig(unittest.TestCase):
    def test_parse_game_input_variants(self) -> None:
        catalog = rr.load_games_catalog()

        g1 = rr.parse_game_input("1", catalog)
        self.assertIsNotNone(g1)
        self.assertEqual(g1["place_id"], "2753915549")
        self.assertEqual(g1["name"], "Blox Fruits")

        g2 = rr.parse_game_input("16732694052", catalog)
        self.assertEqual(g2["name"], "Fisch")

        g3 = rr.parse_game_input(
            "https://www.roblox.com/games/2753915549/Blox-Fruits?privateServerLinkCode=vip_12345",
            catalog,
        )
        self.assertEqual(g3["place_id"], "2753915549")
        self.assertEqual(g3["private_server_code"], "vip_12345")

        g4 = rr.parse_game_input("https://www.roblox.com/vi/games/4520749081/King-Legacy", catalog)
        self.assertEqual(g4["place_id"], "4520749081")

        g5 = rr.parse_game_input("roblox://experiences/start?placeId=8737899170&linkCode=code99", catalog)
        self.assertEqual(g5["place_id"], "8737899170")
        self.assertEqual(g5["private_server_code"], "code99")

        g6 = rr.parse_game_input("https://www.roblox.com/share?code=abc123&type=Server", catalog)
        self.assertEqual(g6["share_url"], "https://www.roblox.com/share?code=abc123&type=Server")

        self.assertIsNone(rr.parse_game_input("https://evil.example.com/games/2753915549", catalog))
        self.assertIsNone(rr.parse_game_input("abc", catalog))

    def test_build_launch_uri(self) -> None:
        spec = {
            "name": "Blox Fruits",
            "place_id": "2753915549",
            "private_server_code": "vip99",
            "share_url": "",
        }
        self.assertEqual(
            rr.build_launch_uri(spec, "experiences"),
            "roblox://experiences/start?placeId=2753915549&linkCode=vip99",
        )
        self.assertEqual(
            rr.build_launch_uri(spec, "legacy"),
            "roblox://placeId=2753915549&linkCode=vip99",
        )
        self.assertEqual(
            rr.build_launch_uri(spec, "https"),
            "https://www.roblox.com/games/2753915549?privateServerLinkCode=vip99",
        )
        share_spec = {"name": "Share", "place_id": "", "private_server_code": "", "share_url": "https://www.roblox.com/share?code=xyz&type=Server"}
        self.assertEqual(rr.build_launch_uri(share_spec, "experiences"), share_spec["share_url"])

    def test_config_roundtrip_and_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            raw = {
                "backend": "su",
                "watch_mode": "multiwindow",
                "check_interval": "12",
                "tabs": [
                    {"package": "com.roblox.client", "label": "Main", "enabled": True, "game_override": None},
                    {"package": "bad;pkg", "label": "Inject", "enabled": True},
                    {
                        "package": "com.roblox.clien1",
                        "label": "Clone1",
                        "enabled": True,
                        "game_override": {"name": "Fisch", "place_id": "16732694052", "private_server_code": "s1"},
                    },
                ],
            }
            rr.save_config(raw, cfg_path)
            loaded = rr.load_config(cfg_path)
            self.assertEqual(loaded["check_interval"], 12)
            self.assertEqual(len(loaded["tabs"]), 2)
            self.assertEqual(loaded["tabs"][1]["game_override"]["place_id"], "16732694052")


class TestSnapshotAndTiling(unittest.TestCase):
    def test_package_prefix_isolation_and_multiwindow(self) -> None:
        pkgs = [
            "com.roblox.client",
            "com.roblox.client.vnggames",
            "com.roblox.clien1",
            "com.roblox.clien10",
        ]
        # Chú ý: com.roblox.client KHÔNG chạy; chỉ có .vnggames (activity com.roblox.client.ActivityNativeMain)
        # và clien10 chạy! Test này đảm bảo không khớp nhầm tiền tố!
        output = "\n".join(
            [
                "PIDOF:com.roblox.client=",
                "PIDOF:com.roblox.client.vnggames=2222",
                "PIDOF:com.roblox.clien1=",
                "PIDOF:com.roblox.clien10=4444",
                "---PS---",
                "2222 com.roblox.client.vnggames",
                "2223 com.roblox.client:push",
                "4444 com.roblox.clien10",
                "---FOCUS---",
                "mCurrentFocus=Window{a1 u0 com.roblox.client.vnggames/com.roblox.client.ActivityNativeMain}",
                "---WINDOWS---",
                "Window #1 Window{a1 u0 com.roblox.client.vnggames/com.roblox.client.ActivityNativeMain} isVisible=true",
                "Window #2 Window{b2 u0 com.roblox.clien10/com.roblox.client.ActivityNativeMain} isVisible=true",
                "---ACTIVITIES---",
                "Task{t1 #101 A=10200:com.roblox.client.vnggames U=0 visible=true}",
                "* Hist #0: ActivityRecord{r1 u0 com.roblox.client.vnggames/com.roblox.client.ActivityNativeMain t101}",
                "Task{t2 #102 A=10201:com.roblox.clien10 U=0 visible=true}",
                "* Hist #0: ActivityRecord{r2 u0 com.roblox.clien10/com.roblox.client.ActivityNativeMain t102}",
            ]
        )
        snap = rr.parse_runtime_snapshot(output, pkgs)

        self.assertFalse(snap["com.roblox.client"].alive)
        self.assertFalse(snap["com.roblox.client"].has_task)
        self.assertFalse(snap["com.roblox.client"].focused)

        self.assertTrue(snap["com.roblox.client.vnggames"].alive)
        self.assertTrue(snap["com.roblox.client.vnggames"].has_task)
        self.assertTrue(snap["com.roblox.client.vnggames"].focused)
        self.assertEqual(snap["com.roblox.client.vnggames"].task_id, 101)

        self.assertFalse(snap["com.roblox.clien1"].alive)
        self.assertTrue(snap["com.roblox.clien10"].alive)
        self.assertTrue(snap["com.roblox.clien10"].visible)
        self.assertFalse(snap["com.roblox.clien10"].focused)
        self.assertEqual(snap["com.roblox.clien10"].task_id, 102)

    def test_crash_dialog_detection(self) -> None:
        pkgs = ["com.roblox.client", "com.roblox.clien1"]
        output = "\n".join(
            [
                "PIDOF:com.roblox.client=1111",
                "PIDOF:com.roblox.clien1=2222",
                "---PS---",
                "1111 com.roblox.client",
                "2222 com.roblox.clien1",
                "---FOCUS---",
                "mCurrentFocus=Window{err u0 Application Error: com.roblox.clien1}",
                "---WINDOWS---",
                "Window #0 Window{err u0 Application Error: com.roblox.clien1}:",
                "---ACTIVITIES---",
                "Task{t1 #11 A=100:com.roblox.client U=0 visible=true}",
                "Task{t2 #12 A=101:com.roblox.clien1 U=0 visible=true}",
            ]
        )
        snap = rr.parse_runtime_snapshot(output, pkgs)
        self.assertFalse(snap["com.roblox.client"].crashed_dialog)
        self.assertTrue(snap["com.roblox.clien1"].crashed_dialog)

    def test_compute_tile_bounds(self) -> None:
        for count in (1, 2, 3, 4):
            for w, h in ((720, 1280), (1280, 720)):
                boxes = rr.compute_tile_bounds(count, w, h)
                self.assertEqual(len(boxes), count)
                for left, top, right, bottom in boxes:
                    self.assertGreaterEqual(left, 0)
                    self.assertGreaterEqual(top, 0)
                    self.assertLess(left, right)
                    self.assertLess(top, bottom)
                    self.assertLessEqual(right, w)
                    self.assertLessEqual(bottom, h)


class TestMonitorAndBackend(unittest.TestCase):
    def test_mock_su_binary_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            su_path = Path(tmp) / "su"
            su_path.write_text(
                "#!/usr/bin/env bash\n"
                "if [ \"$1\" = \"-c\" ] && [ \"$2\" = \"id\" ]; then\n"
                "  echo 'uid=0(root) gid=0(root)'\n"
                "  exit 0\n"
                "fi\n"
                "if [ \"$1\" = \"-c\" ] && [ \"$2\" = \"pm list packages\" ]; then\n"
                "  echo 'package:com.android.settings'\n"
                "  echo 'package:com.roblox.client'\n"
                "  echo 'package:com.roblox.clien1'\n"
                "  echo 'package:com.roblox.client.vnggames'\n"
                "  exit 0\n"
                "fi\n"
                "exit 0\n",
                encoding="utf-8",
            )
            su_path.chmod(0o755)
            with mock.patch.dict(os.environ, {"SU_BIN": str(su_path)}):
                backend = rr.detect_backend("su")
                self.assertIsNotNone(backend)
                self.assertEqual(backend.mode, "su")
                pkgs = rr.detect_roblox_packages(backend)
                self.assertEqual(
                    pkgs,
                    ["com.roblox.clien1", "com.roblox.client", "com.roblox.client.vnggames"],
                )

    def test_multitab_rejoin_and_independent_backoff(self) -> None:
        pkgs = ["com.roblox.client", "com.roblox.clien1", "com.roblox.clien2"]
        state = {
            "com.roblox.client": True,
            "com.roblox.clien1": False,
            "com.roblox.clien2": True,
            "reject_windowing_mode": True,
        }

        def handler(cmd: str) -> rr.CmdResult:
            if "pidof" in cmd:
                lines = []
                for p in pkgs:
                    lines.append(f"PIDOF:{p}={'1001' if state[p] else ''}")
                lines.append("---PS---")
                for p in pkgs:
                    if state[p]:
                        lines.append(f"1001 {p}")
                lines.extend(["---FOCUS---", "mCurrentFocus=Window{1 u0 com.roblox.client/Main}", "---WINDOWS---"])
                lines.append("---ACTIVITIES---")
                for idx, p in enumerate(pkgs, 10):
                    if state[p]:
                        lines.append(f"Task{{t{idx} #{idx} A=100:{p} U=0 visible=true}}")
                return rr.CmdResult(0, "\n".join(lines), "")
            if "wm size" in cmd:
                return rr.CmdResult(0, "Physical size: 720x1280\n", "")
            if "am start --windowingMode 5" in cmd and state["reject_windowing_mode"]:
                return rr.CmdResult(1, "", "Error: Unknown option --windowingMode")
            return rr.CmdResult(0, "Starting: Intent ...\n", "")

        backend = FakeBackend(handler)
        cfg = rr.normalize_config(
            {
                "watch_mode": "multiwindow",
                "freeform_mode": True,
                "auto_tile_windows": True,
                "launch_grace": 10,
                "relaunch_delay": 0,
                "stagger_delay": 0,
                "crash_loop_threshold": 3,
                "crash_loop_window": 90,
                "crash_loop_backoff": 30,
                "tabs": [
                    {"package": "com.roblox.client", "label": "Tab1", "enabled": True},
                    {
                        "package": "com.roblox.clien1",
                        "label": "Tab2",
                        "enabled": True,
                        "game_override": {"name": "Fisch", "place_id": "16732694052", "private_server_code": "vip2"},
                    },
                    {"package": "com.roblox.clien2", "label": "Tab3", "enabled": True},
                ],
            }
        )

        now_clock = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            logger = rr.Logger(Path(tmp) / "test.log", quiet=True)
            monitor = rr.TabMonitor(
                backend,
                cfg,
                logger,
                time_fn=lambda: now_clock[0],
                sleep_fn=lambda _: None,
                status_path=Path(tmp) / "status.json",
            )

            # Ban đầu Tab1 & Tab3 đang chạy sẵn -> chỉ mở Tab2 vào Fisch vip2, và fallback bỏ --windowingMode
            monitor.launch_all_initial()
            self.assertEqual(monitor.states["com.roblox.client"].status, "ALIVE")
            self.assertEqual(monitor.states["com.roblox.clien1"].status, "LAUNCHED")
            self.assertEqual(monitor.states["com.roblox.clien2"].status, "ALIVE")

            launched_fisch = [c for c in backend.commands if "16732694052" in c and "vip2" in c]
            self.assertGreaterEqual(len(launched_fisch), 1)

            # Giả lập Tab2 crash 3 lần liên tiếp sau hết grace period -> Tab2 vào BACKOFF, Tab1 & Tab3 vẫn ALIVE
            for step in range(3):
                now_clock[0] += 15.0
                res = monitor.run_once()
                if step < 2:
                    self.assertEqual(res["com.roblox.clien1"], "relaunch:process_dead")
                else:
                    self.assertEqual(res["com.roblox.clien1"], "backoff_triggered")
                self.assertEqual(res["com.roblox.client"], "ok")
                self.assertEqual(res["com.roblox.clien2"], "ok")

            self.assertEqual(monitor.states["com.roblox.clien1"].status, "BACKOFF")
            status_json = json.loads((Path(tmp) / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(len(status_json["tabs"]), 3)

    def test_watch_modes_scheduled_refresh_and_intent_fallback(self) -> None:
        cfg_mw = rr.normalize_config({"watch_mode": "multiwindow", "launch_grace": 10, "rejoin_interval_min": 60})
        cfg_proc = rr.normalize_config({"watch_mode": "process", "launch_grace": 10, "rejoin_interval_min": 60})
        st = rr.TabRuntimeState(last_launch_ts=100.0)
        lingering = rr.TabHealth("com.roblox.clien1", alive=True, has_task=False, visible=False, focused=False, crashed_dialog=False)

        self.assertEqual(rr.should_relaunch_tab(lingering, st, cfg_mw, 120.0), (True, "task_closed"))
        self.assertEqual(rr.should_relaunch_tab(lingering, st, cfg_proc, 120.0), (False, "ok"))
        self.assertEqual(rr.should_relaunch_tab(lingering, st, cfg_proc, 100.0 + 3600.0), (True, "scheduled_refresh"))

        calls: list[str] = []
        attempt = [0]

        def fallback_handler(cmd: str) -> rr.CmdResult:
            calls.append(cmd)
            if "am start" in cmd and "ACTION_VIEW" in cmd.upper() or ("am start" in cmd and "-d " in cmd):
                attempt[0] += 1
                if attempt[0] == 1:
                    return rr.CmdResult(0, "Error: Activity not started, unable to resolve Intent", "")
            return rr.CmdResult(0, "Starting: Intent ...\n", "")

        ok, msg = rr.launch_tab(
            FakeBackend(fallback_handler),
            "com.roblox.clien1",
            "roblox://experiences/start?placeId=2753915549",
            freeform=False,
            force_stop=False,
            relaunch_delay=0,
            keep_screen_awake=False,
            sleep_fn=lambda _: None,
        )
        self.assertTrue(ok, msg)
        self.assertTrue(any("monkey -p com.roblox.clien1" in c for c in calls))

    def test_enable_freeform_settings_and_shell_script(self) -> None:
        cmds: list[str] = []

        def handler(cmd: str) -> rr.CmdResult:
            cmds.append(cmd)
            return rr.CmdResult(0, "freeform=1", "")

        res = rr.enable_freeform_settings(FakeBackend(handler), ["com.roblox.client", "com.roblox.clien1"])
        self.assertEqual(res["applied_count"], 5)
        self.assertTrue(any("enable_freeform_support 1" in c for c in cmds))
        self.assertTrue(any("FORCE_RESIZE_APP com.roblox.clien1" in c for c in cmds))

    def test_cli_help_and_setup_multitab_script_with_mock_su(self) -> None:
        help_res = subprocess.run(
            [sys.executable, str(REPO_DIR / "roblox_rejoin.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0)
        self.assertIn("launch-all", help_res.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            calls_log = Path(tmp) / "su_calls.log"
            mock_su = bin_dir / "su"
            mock_su.write_text(
                f"#!/usr/bin/env bash\n"
                f"cmd=\"$2\"\n"
                f"printf '%s\\n' \"$cmd\" >> {json.dumps(str(calls_log))}\n"
                f"if [[ \"$cmd\" == \"id\" ]]; then echo 'uid=0(root)'; exit 0; fi\n"
                f"if [[ \"$cmd\" == \"pm list packages\" ]]; then echo 'package:com.roblox.client'; echo 'package:com.roblox.clien1'; exit 0; fi\n"
                f"echo '1'\n",
                encoding="utf-8",
            )
            mock_su.chmod(0o755)
            env = dict(os.environ)
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            sh_res = subprocess.run(
                ["bash", str(REPO_DIR / "setup_multitab.sh"), "enable"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(sh_res.returncode, 0, sh_res.stderr)
            logged = calls_log.read_text(encoding="utf-8")
            self.assertIn("enable_freeform_support 1", logged)
            self.assertIn("FORCE_RESIZE_APP 'com.roblox.clien1'", logged)


if __name__ == "__main__":
    unittest.main(verbosity=2)
