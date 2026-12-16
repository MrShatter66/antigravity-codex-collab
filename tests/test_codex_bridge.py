"""Unit tests for codex_collab bridge, DB schema fault tolerance, and packaging integrity."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from codex_collab import bridge, installer  # noqa: E402


class TestPathAndProjectMatching(unittest.TestCase):
    def test_strip_extended_prefix(self) -> None:
        self.assertEqual(bridge.strip_extended_prefix(r"\\?\D:\work\proj"), r"D:\work\proj")
        self.assertEqual(bridge.strip_extended_prefix(r"\\?\UNC\srv\share"), r"\\srv\share")
        self.assertEqual(bridge.strip_extended_prefix("/tmp/proj"), "/tmp/proj")

    def test_derive_project_name_and_title(self) -> None:
        self.assertEqual(bridge.derive_project_name(r"D:\repos\demo_app"), "demo_app")
        self.assertEqual(bridge.derive_project_name("/home/user/demo_app", "custom"), "custom")
        title = bridge.derive_thread_title("\n  Add edge-case tests for billing  \nsecond line")
        self.assertEqual(title, "[Codex 跑测] Add edge-case tests for billing")
        long_title = bridge.derive_thread_title("A" * 80)
        self.assertTrue(long_title.startswith("[Codex 跑测] "))
        self.assertTrue(long_title.endswith("..."))

    def test_match_existing_project_never_matches_drive_root_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "my_service")
            os.makedirs(sub, exist_ok=True)
            drive_root = os.path.splitdrive(sub)[0] + os.sep if os.name == "nt" else "/"
            projects = [
                {"id": "p_disk", "name": "disk_cleanup", "roots": [{"path": drive_root}]},
                {"id": "p_other", "name": "other", "roots": [{"path": tmp}]},
            ]
            matched = bridge._match_existing_project(projects, sub, "my_service")
            self.assertIsNone(matched)

    def test_match_existing_project_by_name_or_exact_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "alpha")
            os.makedirs(sub, exist_ok=True)
            projects = [
                {"id": "p1", "name": "Alpha", "roots": [{"path": os.path.join(tmp, "other")}]},
                {"id": "p2", "name": "Renamed", "roots": [{"path": sub}]},
            ]
            # Name match takes precedence case-insensitively
            self.assertEqual(bridge._match_existing_project(projects, sub, "alpha")["id"], "p1")
            # Exact root match works when name differs
            self.assertEqual(bridge._match_existing_project(projects, sub, "nonexistent")["id"], "p2")


class TestVersionAndProxyHelpers(unittest.TestCase):
    def test_parse_semver(self) -> None:
        self.assertEqual(bridge._parse_semver("codex-cli 0.178.0-alpha.5"), (0, 178, 0))
        self.assertEqual(bridge._parse_semver("1.2.3"), (1, 2, 3))
        self.assertIsNone(bridge._parse_semver("unknown"))

    def test_check_codex_version_warning_on_old_version(self) -> None:
        fake_res = subprocess.CompletedProcess(
            args=["codex", "--version"], returncode=0, stdout="codex-cli 0.160.0\n", stderr=""
        )
        with mock.patch.object(bridge.subprocess, "run", return_value=fake_res):
            info = bridge._check_codex_version("/fake/codex")
        self.assertFalse(info["compatible"])
        self.assertEqual(info["parsed"], "0.160.0")
        self.assertIn("older than minimum supported", info["warning"])

    def test_read_macos_system_proxies(self) -> None:
        scutil_out = textwrap.dedent(
            """
            <dictionary> {
              HTTPEnable : 1
              HTTPPort : 7890
              HTTPProxy : 127.0.0.1
              HTTPSEnable : 1
              HTTPSPort : 7890
              HTTPSProxy : 127.0.0.1
            }
            """
        )
        fake_res = subprocess.CompletedProcess(
            args=["scutil", "--proxy"], returncode=0, stdout=scutil_out, stderr=""
        )
        with mock.patch.object(bridge.sys, "platform", "darwin"), mock.patch.object(
            bridge.subprocess, "run", return_value=fake_res
        ):
            proxies = bridge._read_macos_system_proxies()
        self.assertEqual(
            proxies,
            {
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
            },
        )

    def test_build_codex_env_injects_no_proxy_with_system_proxy(self) -> None:
        clean_env = {"PATH": ""}
        with mock.patch.dict(os.environ, clean_env, clear=True), mock.patch.object(
            bridge,
            "_detect_system_proxies",
            return_value={"HTTP_PROXY": "http://127.0.0.1:8080", "HTTPS_PROXY": "http://127.0.0.1:8080"},
        ):
            env = bridge.build_codex_env(os.path.abspath("codex"))
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:8080")
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1,::1")


class TestGlobalStateFaultTolerance(unittest.TestCase):
    def _create_valid_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(db_path)
        with conn:
            conn.execute(
                "CREATE TABLE settings (scope TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (scope, key))"
            )
            conn.execute(
                "INSERT INTO settings (scope, key, value) VALUES (?, ?, ?)",
                ("electron-owner-atoms:test", "unified-sidebar-project-order-v1", "[]"),
            )
        conn.close()

    def test_sync_valid_schema_updates_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / ".codex-global-state.sqlite"
            self._create_valid_db(db_path)
            ws = os.path.join(tmp, "proj_a")
            os.makedirs(ws, exist_ok=True)
            legacy_id, warn = bridge.sync_desktop_global_state(
                codex_home=tmp,
                app_server_project_id="app-proj-1",
                project_name="proj_a",
                root_paths=[ws],
                preferred_legacy_id="legacy-1",
                thread_id="thread-1",
            )
            self.assertEqual(legacy_id, "legacy-1")
            self.assertIsNone(warn)
            self.assertEqual(bridge._lookup_legacy_id(tmp, "app-proj-1"), "legacy-1")

            conn = sqlite3.connect(db_path)
            lp = json.loads(
                conn.execute(
                    "SELECT value FROM settings WHERE scope='global' AND key='local-projects'"
                ).fetchone()[0]
            )
            ta = json.loads(
                conn.execute(
                    "SELECT value FROM settings WHERE scope='global' AND key='thread-project-assignments'"
                ).fetchone()[0]
            )
            conn.close()
            self.assertEqual(lp["legacy-1"]["name"], "proj_a")
            self.assertEqual(ta["thread-1"]["projectId"], "legacy-1")

    def test_sync_degrades_gracefully_when_settings_table_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / ".codex-global-state.sqlite"
            conn = sqlite3.connect(db_path)
            with conn:
                conn.execute("CREATE TABLE other_table (id INTEGER PRIMARY KEY)")
            conn.close()

            legacy_id, warn = bridge.sync_desktop_global_state(
                codex_home=tmp,
                app_server_project_id="app-proj-2",
                project_name="proj_b",
                root_paths=[tmp],
                preferred_legacy_id="legacy-2",
            )
            self.assertEqual(legacy_id, "legacy-2")
            self.assertIsNotNone(warn)
            self.assertIn("schema changed", warn)
            self.assertIsNone(bridge._lookup_legacy_id(tmp, "app-proj-2"))

    def test_sync_degrades_gracefully_when_columns_altered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / ".codex-global-state.sqlite"
            conn = sqlite3.connect(db_path)
            with conn:
                conn.execute("CREATE TABLE settings (k TEXT PRIMARY KEY, v TEXT)")
            conn.close()

            legacy_id, warn = bridge.sync_desktop_global_state(
                codex_home=tmp,
                app_server_project_id="app-proj-3",
                project_name="proj_c",
                root_paths=[tmp],
                preferred_legacy_id="legacy-3",
            )
            self.assertEqual(legacy_id, "legacy-3")
            self.assertIsNotNone(warn)


class TestMockAppServerJsonRpc(unittest.TestCase):
    def test_run_task_end_to_end_with_mock_app_server(self) -> None:
        mock_server_code = textwrap.dedent(
            """
            import json, sys

            projects = []
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params") or {}
                if req_id is None:
                    continue
                if method == "initialize":
                    print(json.dumps({"id": req_id, "result": {"serverInfo": {"name": "mock"}}}), flush=True)
                elif method == "project/list":
                    print(json.dumps({"id": req_id, "result": {"data": projects, "nextCursor": None}}), flush=True)
                elif method == "project/create":
                    proj = {"id": "proj-mock-1", "name": params["name"], "roots": params["roots"]}
                    projects.append(proj)
                    print(json.dumps({"id": req_id, "result": {"project": proj}}), flush=True)
                elif method == "thread/start":
                    print(json.dumps({"id": req_id, "result": {"thread": {"id": "thr-mock-1"}}}), flush=True)
                elif method == "thread/name/set":
                    print(json.dumps({"id": req_id, "error": {"code": -32601, "message": "unsupported"}}), flush=True)
                elif method == "thread/metadata/update":
                    print(json.dumps({"id": req_id, "result": {}}), flush=True)
                elif method == "turn/start":
                    print(json.dumps({"id": req_id, "result": {"turn": {"id": "turn-1"}}}), flush=True)
                    # Simulate a server-initiated request to verify non-blocking error reply
                    print(json.dumps({"id": 999, "method": "approval/request", "params": {}}), flush=True)
                    print(json.dumps({
                        "method": "item/completed",
                        "params": {
                            "threadId": params["threadId"],
                            "item": {
                                "type": "commandExecution",
                                "command": "python -m unittest",
                                "exitCode": 0,
                                "status": "completed",
                            },
                        },
                    }), flush=True)
                    print(json.dumps({
                        "method": "item/completed",
                        "params": {
                            "threadId": params["threadId"],
                            "item": {
                                "type": "fileChange",
                                "changes": [{"path": "test_sample.py"}],
                            },
                        },
                    }), flush=True)
                    print(json.dumps({
                        "method": "item/completed",
                        "params": {
                            "threadId": params["threadId"],
                            "item": {
                                "type": "agentMessage",
                                "phase": "final_answer",
                                "text": "All mock tests passed.",
                            },
                        },
                    }), flush=True)
                    print(json.dumps({
                        "method": "turn/completed",
                        "params": {
                            "threadId": params["threadId"],
                            "turn": {"id": "turn-1", "status": "completed", "error": None},
                        },
                    }), flush=True)
            """
        )

        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "mock_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            ws_dir = Path(tmp) / "demo_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                res = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Supplement tests and run unittest",
                    mode="test-and-supplement",
                    reasoning_effort="high",
                    timeout=20,
                    quiet=True,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["exitCode"], 0)
            self.assertEqual(res["project"]["name"], "demo_repo")
            self.assertTrue(res["project"]["created"])
            self.assertEqual(res["threadId"], "thr-mock-1")
            self.assertEqual(res["filesChanged"], ["test_sample.py"])
            self.assertEqual(res["commandsExecuted"][0]["exitCode"], 0)
            self.assertEqual(res["summary"], "All mock tests passed.")
            # Non-fatal thread/name/set error should surface in warnings without failing the turn
            self.assertTrue(any("thread/name/set" in w for w in res.get("warnings", [])))

    def test_active_turn_exceeding_idle_window_is_not_interrupted(self) -> None:
        mock_server_code = textwrap.dedent(
            """
            import json, sys, time

            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params") or {}
                if req_id is None:
                    continue
                if method == "initialize":
                    print(json.dumps({"id": req_id, "result": {"serverInfo": {"name": "mock"}}}), flush=True)
                elif method == "project/list":
                    print(json.dumps({"id": req_id, "result": {"data": [], "nextCursor": None}}), flush=True)
                elif method == "project/create":
                    proj = {"id": "proj-active-1", "name": params["name"], "roots": params["roots"]}
                    print(json.dumps({"id": req_id, "result": {"project": proj}}), flush=True)
                elif method == "thread/start":
                    print(json.dumps({"id": req_id, "result": {"thread": {"id": "thr-active-1"}}}), flush=True)
                elif method in ("thread/name/set", "thread/metadata/update"):
                    print(json.dumps({"id": req_id, "result": {}}), flush=True)
                elif method == "turn/start":
                    tid = params["threadId"]
                    print(json.dumps({"id": req_id, "result": {"turn": {"id": "turn-active"}}}), flush=True)
                    events = [
                        {"method": "item/started", "params": {"threadId": tid, "item": {"type": "commandExecution", "command": "pytest"}}},
                        {"method": "item/agentMessage/delta", "params": {"threadId": tid, "delta": "working..."}},
                        {"method": "item/agentMessage/delta", "params": {"threadId": tid, "delta": "still working..."}},
                        {"method": "item/completed", "params": {"threadId": tid, "item": {"type": "commandExecution", "command": "pytest", "exitCode": 0, "status": "completed"}}},
                    ]
                    for ev in events:
                        time.sleep(0.15)
                        print(json.dumps(ev), flush=True)
                    print(json.dumps({
                        "method": "item/completed",
                        "params": {
                            "threadId": tid,
                            "item": {"type": "agentMessage", "phase": "final_answer", "text": "Long active run done."},
                        },
                    }), flush=True)
                    print(json.dumps({
                        "method": "turn/completed",
                        "params": {"threadId": tid, "turn": {"id": "turn-active", "status": "completed", "error": None}},
                    }), flush=True)
            """
        )

        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "mock_active_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            ws_dir = Path(tmp) / "active_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                res = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Run long active test suite",
                    timeout=0,
                    idle_timeout=0.35,
                    quiet=True,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["exitCode"], 0)
            self.assertEqual(res["turnStatus"], "completed")
            self.assertEqual(res["summary"], "Long active run done.")

    def test_silent_turn_triggers_idle_timeout_with_structured_json_and_thread_id(self) -> None:
        mock_server_code = textwrap.dedent(
            """
            import json, sys, time

            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params") or {}
                if req_id is None:
                    continue
                if method == "initialize":
                    print(json.dumps({"id": req_id, "result": {"serverInfo": {"name": "mock"}}}), flush=True)
                elif method == "project/list":
                    print(json.dumps({"id": req_id, "result": {"data": [], "nextCursor": None}}), flush=True)
                elif method == "project/create":
                    proj = {"id": "proj-idle-1", "name": params["name"], "roots": params["roots"]}
                    print(json.dumps({"id": req_id, "result": {"project": proj}}), flush=True)
                elif method == "thread/start":
                    print(json.dumps({"id": req_id, "result": {"thread": {"id": "thr-idle-1"}}}), flush=True)
                elif method in ("thread/name/set", "thread/metadata/update"):
                    print(json.dumps({"id": req_id, "result": {}}), flush=True)
                elif method == "turn/start":
                    tid = params["threadId"]
                    print(json.dumps({"id": req_id, "result": {"turn": {"id": "turn-idle"}}}), flush=True)
                    print(json.dumps({
                        "method": "item/completed",
                        "params": {
                            "threadId": tid,
                            "item": {"type": "fileChange", "changes": [{"path": "partial_test.py"}]},
                        },
                    }), flush=True)
                    time.sleep(2.0)
            """
        )

        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "mock_idle_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            ws_dir = Path(tmp) / "idle_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                res = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Hang silently after one file change",
                    timeout=0,
                    idle_timeout=0.3,
                    quiet=True,
                )

            self.assertFalse(res["ok"])
            self.assertEqual(res["exitCode"], 124)
            self.assertEqual(res["turnStatus"], "timedOut")
            self.assertEqual(res["threadId"], "thr-idle-1")
            self.assertEqual(res["filesChanged"], ["partial_test.py"])
            self.assertEqual(res["turnError"]["kind"], "idle")

    def test_cli_progress_logs_to_stderr_only_keeping_stdout_pure_json(self) -> None:
        mock_server_code = textwrap.dedent(
            """
            import json, sys

            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params") or {}
                if req_id is None:
                    continue
                if method == "initialize":
                    print(json.dumps({"id": req_id, "result": {"serverInfo": {"name": "mock"}}}), flush=True)
                elif method == "project/list":
                    print(json.dumps({"id": req_id, "result": {"data": [], "nextCursor": None}}), flush=True)
                elif method == "project/create":
                    proj = {"id": "proj-cli-1", "name": params["name"], "roots": params["roots"]}
                    print(json.dumps({"id": req_id, "result": {"project": proj}}), flush=True)
                elif method == "thread/start":
                    print(json.dumps({"id": req_id, "result": {"thread": {"id": "thr-cli-1"}}}), flush=True)
                elif method == "thread/resume":
                    print(json.dumps({"id": req_id, "result": {"thread": {"id": params["threadId"]}}}), flush=True)
                elif method in ("thread/name/set", "thread/metadata/update"):
                    print(json.dumps({"id": req_id, "result": {}}), flush=True)
                elif method == "turn/start":
                    tid = params["threadId"]
                    print(json.dumps({"id": req_id, "result": {"turn": {"id": "turn-cli"}}}), flush=True)
                    print(json.dumps({
                        "method": "item/completed",
                        "params": {
                            "threadId": tid,
                            "item": {"type": "agentMessage", "phase": "final_answer", "text": "CLI run passed."},
                        },
                    }), flush=True)
                    print(json.dumps({
                        "method": "turn/completed",
                        "params": {"threadId": tid, "turn": {"id": "turn-cli", "status": "completed", "error": None}},
                    }), flush=True)
            """
        )

        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "mock_cli_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            ws_dir = Path(tmp) / "cli_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = bridge.main(
                        ["run-task", "--workspace", str(ws_dir), "--prompt", "Run tests"]
                    )
                self.assertEqual(rc, 0)
                parsed = json.loads(out_buf.getvalue())
                self.assertTrue(parsed["ok"])
                self.assertIn("[codex-bridge", err_buf.getvalue())

                quiet_out = io.StringIO()
                quiet_err = io.StringIO()
                with contextlib.redirect_stdout(quiet_out), contextlib.redirect_stderr(quiet_err):
                    rc_q = bridge.main(
                        ["run-task", "--workspace", str(ws_dir), "--prompt", "Run tests", "--quiet"]
                    )
                self.assertEqual(rc_q, 0)
                self.assertTrue(json.loads(quiet_out.getvalue())["ok"])
                self.assertEqual(quiet_err.getvalue(), "")


class TestSessionContinuityAndDerivedTasks(unittest.TestCase):
    """Verify same test-task and derived turns always stay on the same Codex conversation."""

    def _write_stateful_mock_server(self, script_path: Path, state_path: Path) -> None:
        code = textwrap.dedent(
            f"""
            import json, os, sys, time

            STATE_PATH = {str(state_path)!r}

            def load_state():
                if os.path.isfile(STATE_PATH):
                    with open(STATE_PATH, "r", encoding="utf-8") as fh:
                        return json.load(fh)
                return {{
                    "counter": 0,
                    "threads": {{}},
                    "deleted": [],
                    "hang_calls": [],
                    "turn_calls": 0,
                    "events": [],
                    "remote_threads": [],
                }}

            def save_state(st):
                with open(STATE_PATH, "w", encoding="utf-8") as fh:
                    json.dump(st, fh)

            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params") or {{}}
                if req_id is None:
                    continue

                if method == "initialize":
                    print(json.dumps({{"id": req_id, "result": {{"serverInfo": {{"name": "mock"}}}}}}), flush=True)
                elif method == "project/list":
                    print(json.dumps({{"id": req_id, "result": {{"data": [], "nextCursor": None}}}}), flush=True)
                elif method == "project/create":
                    proj = {{"id": "proj-sess-1", "name": params["name"], "roots": params["roots"]}}
                    print(json.dumps({{"id": req_id, "result": {{"project": proj}}}}), flush=True)
                elif method == "thread/list":
                    st = load_state()
                    print(json.dumps({{"id": req_id, "result": {{"data": st.get("remote_threads", [])}}}}), flush=True)
                elif method == "thread/start":
                    st = load_state()
                    st["counter"] += 1
                    tid = f"thr-{{st['counter']}}"
                    st["threads"][tid] = {{"id": tid, "name": None, "cwd": params.get("cwd")}}
                    st["events"].append({{"method": "thread/start", "threadId": tid}})
                    save_state(st)
                    print(json.dumps({{"id": req_id, "result": {{"thread": {{"id": tid}}}}}}), flush=True)
                elif method == "thread/name/set":
                    st = load_state()
                    tid = params.get("threadId")
                    if tid in st["threads"]:
                        st["threads"][tid]["name"] = params.get("name")
                        save_state(st)
                    print(json.dumps({{"id": req_id, "result": {{}}}}), flush=True)
                elif method == "thread/resume":
                    st = load_state()
                    tid = params.get("threadId")
                    if tid in st.get("deleted", []):
                        print(json.dumps({{"id": req_id, "error": {{"code": -32000, "message": f"thread {{tid}} not found"}}}}), flush=True)
                    else:
                        tmeta = st["threads"].get(tid) or {{"id": tid, "name": None}}
                        st["events"].append({{"method": "thread/resume", "threadId": tid}})
                        save_state(st)
                        print(json.dumps({{"id": req_id, "result": {{"thread": tmeta}}}}), flush=True)
                elif method == "thread/metadata/update":
                    print(json.dumps({{"id": req_id, "result": {{}}}}), flush=True)
                elif method == "turn/start":
                    st = load_state()
                    st["turn_calls"] += 1
                    call_idx = st["turn_calls"]
                    tid = params["threadId"]
                    prompt_text = ""
                    if params.get("input"):
                        prompt_text = params["input"][0].get("text", "")
                    st["events"].append({{"method": "turn/start", "threadId": tid, "prompt": prompt_text}})
                    save_state(st)
                    print(json.dumps({{"id": req_id, "result": {{"turn": {{"id": f"turn-{{call_idx}}"}}}}}}), flush=True)
                    if call_idx in st.get("hang_calls", []):
                        time.sleep(2.0)
                        continue
                    print(json.dumps({{
                        "method": "item/completed",
                        "params": {{
                            "threadId": tid,
                            "item": {{"type": "agentMessage", "phase": "final_answer", "text": f"Turn {{call_idx}} ok on {{tid}}"}},
                        }},
                    }}), flush=True)
                    print(json.dumps({{
                        "method": "turn/completed",
                        "params": {{"threadId": tid, "turn": {{"id": f"turn-{{call_idx}}", "status": "completed", "error": None}}}},
                    }}), flush=True)
            """
        )
        script_path.write_text(code, encoding="utf-8")

    def test_same_task_key_reuses_thread_across_derived_modes_while_new_task_key_isolates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "stateful_mock.py"
            state_path = Path(tmp) / "state.json"
            self._write_stateful_mock_server(script_path, state_path)
            ws_dir = Path(tmp) / "sample_service"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            clean_env = {k: v for k, v in os.environ.items() if k not in ("ANTIGRAVITY_ROOT_CONVERSATION_ID", "ANTIGRAVITY_CONVERSATION_ID", "CODEX_COLLAB_CONVERSATION_ID", "CODEX_COLLAB_TASK_KEY")}
            with mock.patch.dict(os.environ, clean_env, clear=True), mock.patch.object(
                bridge, "find_codex_exe", return_value=sys.executable
            ), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(
                bridge, "get_codex_home", return_value=str(codex_home)
            ), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                r1 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="M1 initial test supplementation",
                    mode="test-and-supplement",
                    task_key="m1-core",
                    quiet=True,
                )
                r2 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Antigravity fixed 7 bugs; run regression",
                    mode="run-tests",
                    task_key="m1-core",
                    quiet=True,
                )
                r3 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="M2 billing tests (distinct test task)",
                    mode="test-and-supplement",
                    task_key="m2-billing",
                    quiet=True,
                )
                r4 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Add extra edge cases for M1",
                    mode="supplement-tests",
                    task_key="m1-core",
                    quiet=True,
                )

            self.assertEqual(r1["threadId"], "thr-1")
            self.assertFalse(r1["threadReused"])
            self.assertEqual(r1["threadResolution"], "new-task-key")
            self.assertEqual(r1["taskKey"], "m1-core")

            self.assertEqual(r2["threadId"], "thr-1")
            self.assertTrue(r2["threadReused"])
            self.assertEqual(r2["threadResolution"], "task-key")
            self.assertEqual(r2["threadTitle"], r1["threadTitle"])

            self.assertEqual(r3["threadId"], "thr-2")
            self.assertFalse(r3["threadReused"])
            self.assertEqual(r3["threadResolution"], "new-task-key")

            self.assertEqual(r4["threadId"], "thr-1")
            self.assertTrue(r4["threadReused"])
            self.assertEqual(r4["threadResolution"], "task-key")

            state = json.loads(state_path.read_text(encoding="utf-8"))
            turn_events = [e for e in state["events"] if e["method"] == "turn/start"]
            self.assertIn("同任务衍生续跑", turn_events[1]["prompt"])
            self.assertNotIn("同任务衍生续跑", turn_events[0]["prompt"])

    def test_ambient_antigravity_conversation_auto_reuses_thread_and_new_thread_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "stateful_mock.py"
            state_path = Path(tmp) / "state.json"
            self._write_stateful_mock_server(script_path, state_path)
            ws_dir = Path(tmp) / "auto_conv_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            env = {k: v for k, v in os.environ.items() if k not in ("CODEX_COLLAB_CONVERSATION_ID", "CODEX_COLLAB_TASK_KEY")}
            env["ANTIGRAVITY_ROOT_CONVERSATION_ID"] = "conv-unit-1"
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                bridge, "find_codex_exe", return_value=sys.executable
            ), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(
                bridge, "get_codex_home", return_value=str(codex_home)
            ), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                r1 = bridge.run_task(workspace_dir=str(ws_dir), user_prompt="Initial test", quiet=True)
                r2 = bridge.run_task(workspace_dir=str(ws_dir), user_prompt="Derived bugfix regression", mode="run-tests", quiet=True)
                r3 = bridge.run_task(workspace_dir=str(ws_dir), user_prompt="Force new task thread", new_thread=True, quiet=True)
                r4 = bridge.run_task(workspace_dir=str(ws_dir), user_prompt="Follow-up on new task thread", quiet=True)

            self.assertEqual(r1["threadId"], "thr-1")
            self.assertFalse(r1["threadReused"])
            self.assertEqual(r2["threadId"], "thr-1")
            self.assertTrue(r2["threadReused"])
            self.assertEqual(r2["threadResolution"], "conversation-auto")
            self.assertEqual(r3["threadId"], "thr-2")
            self.assertFalse(r3["threadReused"])
            self.assertEqual(r3["threadResolution"], "new-forced")
            self.assertEqual(r4["threadId"], "thr-2")
            self.assertTrue(r4["threadReused"])
            self.assertEqual(r4["threadResolution"], "conversation-auto")

    def test_pre_turn_binding_survives_idle_timeout_for_derived_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "stateful_mock.py"
            state_path = Path(tmp) / "state.json"
            self._write_stateful_mock_server(script_path, state_path)
            state_path.write_text(
                json.dumps({
                    "counter": 0,
                    "threads": {},
                    "deleted": [],
                    "hang_calls": [1],
                    "turn_calls": 0,
                    "events": [],
                    "remote_threads": [],
                }),
                encoding="utf-8",
            )
            ws_dir = Path(tmp) / "timeout_resume_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                r1 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Long turn that times out",
                    task_key="m1-timeout",
                    idle_timeout=0.25,
                    quiet=True,
                )
                r2 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Continue remaining tests",
                    task_key="m1-timeout",
                    idle_timeout=5.0,
                    quiet=True,
                )

            self.assertFalse(r1["ok"])
            self.assertEqual(r1["turnStatus"], "timedOut")
            self.assertEqual(r1["threadId"], "thr-1")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["threadReused"])
            self.assertEqual(r2["threadId"], "thr-1")
            self.assertEqual(r2["threadResolution"], "task-key")

    def test_deleted_bound_thread_falls_back_cleanly_to_new_thread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "stateful_mock.py"
            state_path = Path(tmp) / "state.json"
            self._write_stateful_mock_server(script_path, state_path)
            ws_dir = Path(tmp) / "deleted_thread_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                r1 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="First run",
                    task_key="m1-del",
                    quiet=True,
                )
                st = json.loads(state_path.read_text(encoding="utf-8"))
                st["deleted"].append(r1["threadId"])
                state_path.write_text(json.dumps(st), encoding="utf-8")

                r2 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Second run after user deleted thread",
                    task_key="m1-del",
                    quiet=True,
                )
                r3 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Third run reuses recreated thread",
                    task_key="m1-del",
                    quiet=True,
                )

            self.assertEqual(r1["threadId"], "thr-1")
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["threadId"], "thr-2")
            self.assertFalse(r2["threadReused"])
            self.assertEqual(r2["threadResolution"], "recreated-after-missing")
            self.assertTrue(any("Failed to resume thread thr-1" in w for w in r2.get("warnings", [])))
            self.assertEqual(r3["threadId"], "thr-2")
            self.assertTrue(r3["threadReused"])

    def test_reuse_latest_falls_back_to_app_server_thread_list_and_list_sessions_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "stateful_mock.py"
            state_path = Path(tmp) / "state.json"
            self._write_stateful_mock_server(script_path, state_path)
            ws_dir = Path(tmp) / "latest_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            state_path.write_text(
                json.dumps({
                    "counter": 10,
                    "threads": {
                        "thr-remote-99": {
                            "id": "thr-remote-99",
                            "name": "[Codex 跑测] Existing remote run",
                            "cwd": str(ws_dir),
                        }
                    },
                    "deleted": [],
                    "hang_calls": [],
                    "turn_calls": 0,
                    "events": [],
                    "remote_threads": [
                        {
                            "id": "thr-remote-99",
                            "cwd": str(ws_dir),
                            "originator": bridge.CLIENT_INFO["name"],
                            "name": "[Codex 跑测] Existing remote run",
                        }
                    ],
                }),
                encoding="utf-8",
            )

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(bridge, "get_codex_home", return_value=str(codex_home)), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                r1 = bridge.run_task(
                    workspace_dir=str(ws_dir),
                    user_prompt="Continue latest remote bridge thread",
                    reuse_latest=True,
                    quiet=True,
                )
                out_buf = io.StringIO()
                with contextlib.redirect_stdout(out_buf):
                    rc = bridge.main(["list-sessions", "--workspace", str(ws_dir)])

            self.assertTrue(r1["ok"])
            self.assertEqual(r1["threadId"], "thr-remote-99")
            self.assertTrue(r1["threadReused"])
            self.assertEqual(r1["threadResolution"], "reuse-latest-app-server")
            self.assertEqual(r1["threadTitle"], "[Codex 跑测] Existing remote run")
            self.assertEqual(rc, 0)
            sessions_payload = json.loads(out_buf.getvalue())
            self.assertTrue(sessions_payload["ok"])
            self.assertTrue(
                any(s["threadId"] == "thr-remote-99" for s in sessions_payload["sessions"])
            )


class TestRepositoryIntegrityAndInstaller(unittest.TestCase):
    def test_bridge_script_matches_package_module(self) -> None:
        pkg_bridge = (REPO_ROOT / "src" / "codex_collab" / "bridge.py").read_bytes()
        skill_bridge = (
            REPO_ROOT / "skills" / "codex-collab" / "scripts" / "codex_bridge.py"
        ).read_bytes()
        self.assertEqual(pkg_bridge, skill_bridge)

    def test_no_hardcoded_local_user_paths(self) -> None:
        checked_files = [
            REPO_ROOT / "plugin.json",
            REPO_ROOT / "pyproject.toml",
            REPO_ROOT / "README.md",
            REPO_ROOT / "LICENSE",
            REPO_ROOT / "CHANGELOG.md",
            REPO_ROOT / "install.py",
            REPO_ROOT / "rules" / "AGENTS.md",
            REPO_ROOT / "skills" / "codex-collab" / "SKILL.md",
            REPO_ROOT / "skills" / "codex-collab" / "scripts" / "codex_bridge.py",
            REPO_ROOT / "src" / "codex_collab" / "__init__.py",
            REPO_ROOT / "src" / "codex_collab" / "bridge.py",
            REPO_ROOT / "src" / "codex_collab" / "installer.py",
            REPO_ROOT / "scripts" / "build_packages.py",
            REPO_ROOT / "tests" / "test_codex_bridge.py",
        ]
        dynamic_tokens = {Path.home().name}
        if REPO_ROOT.name not in ("codex-collab", "antigravity-codex-collab"):
            dynamic_tokens.add(REPO_ROOT.name)
        forbidden_tokens = tuple(sorted(t for t in dynamic_tokens if len(t) >= 3))
        user_home_rx = re.compile(
            r"(?:[A-Za-z]:\\Users\\(?!Public\b|<)[A-Za-z0-9_.-]+|/Users/(?!<)[A-Za-z0-9_.-]+/)"
        )
        for fpath in checked_files:
            text = fpath.read_text(encoding="utf-8")
            for token in forbidden_tokens:
                self.assertNotIn(
                    token,
                    text,
                    msg=f"Found forbidden machine-specific token {token!r} in {fpath}",
                )
            self.assertIsNone(
                user_home_rx.search(text),
                msg=f"Found hardcoded user home directory path in {fpath}",
            )

    def test_installer_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "plugins" / "codex-collab"
            install_res = installer.install_plugin(REPO_ROOT, target)
            self.assertTrue(install_res["ok"])
            self.assertEqual(installer.verify_installation(target), [])

            uninstall_res = installer.uninstall_plugin(target)
            self.assertTrue(uninstall_res["removed"])
            self.assertFalse(target.exists())

    def test_manifest_versions_and_release_links_consistent(self) -> None:
        expected_ver = bridge.BRIDGE_VERSION
        plugin_meta = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin_meta["version"], expected_ver)

        pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{expected_ver}"', pyproject_text)

        builder_text = (REPO_ROOT / "scripts" / "build_packages.py").read_text(encoding="utf-8")
        self.assertIn(f'VERSION = "{expected_ver}"', builder_text)

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("### Agent 一键安装", readme_text)
        self.assertIn("### 手动安装", readme_text)
        self.assertNotIn("面向人类", readme_text)
        self.assertNotIn("人类开发者", readme_text)
        release_links = sorted(set(re.findall(r"\./releases/([A-Za-z0-9._-]+)", readme_text)))
        self.assertTrue(release_links, "Expected release artifact links in README.md")
        for filename in release_links:
            self.assertTrue(
                (REPO_ROOT / "releases" / filename).is_file(),
                msg=f"README links missing release artifact: releases/{filename}",
            )


if __name__ == "__main__":
    unittest.main()
