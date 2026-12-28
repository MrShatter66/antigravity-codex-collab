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
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import codex_collab  # noqa: E402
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


class TestModelAndReasoningDefaults(unittest.TestCase):
    def test_public_defaults_match_bridge(self) -> None:
        for name, expected in (
            ("DEFAULT_CODEX_MODEL", "gpt-6.3-astra"),
            ("DEFAULT_REASONING_EFFORT", "high"),
        ):
            with self.subTest(name=name):
                self.assertIn(name, codex_collab.__all__)
                self.assertEqual(getattr(codex_collab, name), expected)
                self.assertEqual(getattr(bridge, name), expected)

    def test_normalize_model_and_reasoning_effort_defaults_and_aliases(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CODEX_COLLAB_MODEL", "CODEX_COLLAB_REASONING_EFFORT")
        }
        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertEqual(bridge.normalize_model_name(None), "gpt-6.3-astra")
            self.assertEqual(bridge.normalize_model_name("6.3 Astra"), "gpt-6.3-astra")
            self.assertEqual(bridge.normalize_model_name("GPT-6.3-Astra"), "gpt-6.3-astra")
            self.assertEqual(bridge.normalize_model_name("inherit"), "")

            self.assertEqual(bridge.normalize_reasoning_effort(None), "high")
            self.assertEqual(bridge.normalize_reasoning_effort("高"), "high")
            self.assertEqual(bridge.normalize_reasoning_effort("超高"), "xhigh")
            self.assertEqual(bridge.normalize_reasoning_effort("inherit"), "")

        with mock.patch.dict(
            os.environ,
            {
                "CODEX_COLLAB_MODEL": "6.2-astra",
                "CODEX_COLLAB_REASONING_EFFORT": "中",
            },
            clear=False,
        ):
            self.assertEqual(bridge.normalize_model_name(None), "gpt-6.2-astra")
            self.assertEqual(bridge.normalize_reasoning_effort(None), "medium")

    def test_blank_arguments_fall_back_to_environment_then_defaults(self) -> None:
        for model, effort, expected_model, expected_effort in (
            ("  GPT\t6.2   ASTRA ", " 中\n", "gpt-6.2-astra", "medium"),
            (" \t", "\n ", "gpt-6.3-astra", "high"),
        ):
            env = {"CODEX_COLLAB_MODEL": model, "CODEX_COLLAB_REASONING_EFFORT": effort}
            with mock.patch.dict(os.environ, env):
                for blank in (None, "", " \t\n\u3000"):
                    with self.subTest(env=env, blank=blank):
                        self.assertEqual(bridge.normalize_model_name(blank), expected_model)
                        self.assertEqual(bridge.normalize_reasoning_effort(blank), expected_effort)

    def test_explicit_aliases_and_custom_values_override_environment(self) -> None:
        env = {"CODEX_COLLAB_MODEL": "env-model", "CODEX_COLLAB_REASONING_EFFORT": "low"}
        with mock.patch.dict(os.environ, env):
            for raw, expected in (
                (" GPT\t6.3  AsTrA ", "gpt-6.3-astra"),
                ("6.3-ASTRA", "gpt-6.3-astra"),
                (" 6.2\u3000ASTRA ", "gpt-6.2-astra"),
                ("GPT-6.2-ASTRA", "gpt-6.2-astra"),
                ("  Vendor/Custom-X\t Preview  ", "Vendor/Custom-X Preview"),
            ):
                with self.subTest(model=raw):
                    self.assertEqual(bridge.normalize_model_name(raw), expected)
            for raw, expected in (
                (" 低 ", "low"), ("中", "medium"), (" 高\t", "high"),
                ("超高", "xhigh"), ("极高", "xhigh"), ("最高", "max"),
                (" XHiGh\n", "xhigh"), ("ULTRA", "ultra"), ("Persistent", "persistent"),
            ):
                with self.subTest(effort=raw):
                    self.assertEqual(bridge.normalize_reasoning_effort(raw), expected)

    def test_inheritance_keywords_from_arguments_and_environment(self) -> None:
        for token in (" InHeRiT ", "\tCONFIG", "Default\n"):
            with self.subTest(token=token), mock.patch.dict(os.environ, {
                "CODEX_COLLAB_MODEL": "6.2 Astra", "CODEX_COLLAB_REASONING_EFFORT": "中",
            }):
                self.assertEqual(bridge.normalize_model_name(token), "")
                self.assertEqual(bridge.normalize_reasoning_effort(token), "")
                os.environ["CODEX_COLLAB_MODEL"] = token
                os.environ["CODEX_COLLAB_REASONING_EFFORT"] = token
                self.assertEqual(bridge.normalize_model_name(), "")
                self.assertEqual(bridge.normalize_reasoning_effort(), "")


class TestDoctorModelAvailability(unittest.TestCase):
    def _check_availability(self, response: dict | Exception, expected: bool | None) -> None:
        version = {"parsed": "0.178.0", "compatible": True, "warning": None}
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(bridge, "get_codex_home", return_value=tmp),
            mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable),
            mock.patch.object(bridge, "is_codex_desktop_running", return_value=False),
            mock.patch.object(bridge, "_check_codex_version", return_value=version),
            mock.patch.object(bridge, "AppServerClient", autospec=True) as client,
            mock.patch.dict(os.environ, {
                "CODEX_COLLAB_MODEL": "6.2 Astra", "CODEX_COLLAB_REASONING_EFFORT": "低",
            }),
        ):
            server = client.return_value.__enter__.return_value
            server.list_projects.return_value = [{"id": "project-1"}]
            server.request.side_effect = [response]
            report = bridge.run_doctor()

        server.request.assert_called_once_with("model/list", {})
        self.assertTrue(report["ok"])
        self.assertTrue(report["appServerReachable"])
        self.assertEqual(report["projectCount"], 1)
        self.assertEqual(report["defaultModel"], "gpt-6.3-astra")
        self.assertEqual(report["defaultReasoningEffort"], "high")
        self.assertIs(report["defaultModelAvailable"], expected)

    def test_model_list_matches_either_id_or_model(self) -> None:
        for field in ("id", "model"):
            with self.subTest(field=field):
                entry = {"id": "other", "model": "other", field: "gpt-6.3-astra"}
                self._check_availability({"data": [None, {"id": "other"}, entry]}, True)

    def test_empty_list_and_similar_models_do_not_match(self) -> None:
        self._check_availability({"data": []}, False)
        self._check_availability({"data": [
            {"id": "gpt-6.3-astra-preview"}, {"model": "gpt-6.2-astra"},
            {"name": "gpt-6.3-astra"}, "gpt-6.3-astra",
        ]}, False)

    def test_unsupported_model_list_preserves_server_health(self) -> None:
        self._check_availability(RuntimeError("model/list unsupported"), None)

    def test_missing_or_malformed_model_data_is_unknown(self) -> None:
        for response in ({}, {"data": None}, {"data": {"id": "gpt-6.3-astra"}}):
            with self.subTest(response=response):
                self._check_availability(response, None)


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

    @contextlib.contextmanager
    def _mock_model_server(self) -> Iterator[tuple[Path, list[list[str]], Path]]:
        with tempfile.TemporaryDirectory() as tmp:
            rpc_log = Path(tmp) / "rpc_calls.jsonl"
            mock_server_code = textwrap.dedent(
                f"""
                import json, sys

                LOG_PATH = {str(rpc_log)!r}

                def record(entry):
                    with open(LOG_PATH, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(entry) + "\\n")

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
                    if method in ("thread/start", "thread/resume", "turn/start"):
                        record({{"method": method, "params": params}})
                    if method == "initialize":
                        print(json.dumps({{"id": req_id, "result": {{"serverInfo": {{"name": "mock"}}}}}}), flush=True)
                    elif method == "project/list":
                        print(json.dumps({{"id": req_id, "result": {{"data": [], "nextCursor": None}}}}), flush=True)
                    elif method == "project/create":
                        proj = {{"id": "proj-m-1", "name": params["name"], "roots": params["roots"]}}
                        print(json.dumps({{"id": req_id, "result": {{"project": proj}}}}), flush=True)
                    elif method == "thread/start":
                        print(json.dumps({{"id": req_id, "result": {{"thread": {{"id": "thr-model-1"}}}}}}), flush=True)
                    elif method == "thread/resume":
                        print(json.dumps({{"id": req_id, "result": {{"thread": {{"id": params["threadId"]}}}}}}), flush=True)
                    elif method in ("thread/name/set", "thread/metadata/update"):
                        print(json.dumps({{"id": req_id, "result": {{}}}}), flush=True)
                    elif method == "turn/start":
                        tid = params["threadId"]
                        print(json.dumps({{"id": req_id, "result": {{"turn": {{"id": "turn-m"}}}}}}), flush=True)
                        print(json.dumps({{
                            "method": "item/completed",
                            "params": {{
                                "threadId": tid,
                                "item": {{"type": "agentMessage", "phase": "final_answer", "text": "Model check ok."}},
                            }},
                        }}), flush=True)
                        print(json.dumps({{
                            "method": "turn/completed",
                            "params": {{"threadId": tid, "turn": {{"id": "turn-m", "status": "completed", "error": None}}}},
                        }}), flush=True)
                """
            )
            script_path = Path(tmp) / "mock_model_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            ws_dir = Path(tmp) / "model_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            seen_cmds: list[list[str]] = []
            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                seen_cmds.append(list(cmd))
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("CODEX_COLLAB_MODEL", "CODEX_COLLAB_REASONING_EFFORT")
            }
            with mock.patch.dict(os.environ, clean_env, clear=True), mock.patch.object(
                bridge, "find_codex_exe", return_value=sys.executable
            ), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(
                bridge, "get_codex_home", return_value=str(codex_home)
            ), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                yield ws_dir, seen_cmds, rpc_log

    def test_run_task_defaults_to_gpt_6_3_astra_high_on_new_and_resumed_threads(self) -> None:
        with self._mock_model_server() as (ws_dir, seen_cmds, rpc_log):
            r1 = bridge.run_task(
                workspace_dir=str(ws_dir),
                user_prompt="Initial test run with default model",
                task_key="model-check",
                quiet=True,
            )
            r2 = bridge.run_task(
                workspace_dir=str(ws_dir),
                user_prompt="Follow-up regression with default model",
                mode="run-tests",
                task_key="model-check",
                quiet=True,
            )

            self.assertTrue(r1["ok"])
            self.assertEqual(r1["model"], "gpt-6.3-astra")
            self.assertEqual(r1["reasoningEffort"], "high")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["threadReused"])
            self.assertEqual(r2["model"], "gpt-6.3-astra")
            self.assertEqual(r2["reasoningEffort"], "high")

            self.assertEqual(len(seen_cmds), 2)
            for cmd in seen_cmds:
                self.assertIn('model="gpt-6.3-astra"', cmd)
                self.assertIn('model_reasoning_effort="high"', cmd)

            recorded = [
                json.loads(line)
                for line in rpc_log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            by_method = {m: [e["params"] for e in recorded if e["method"] == m] for m in ("thread/start", "thread/resume", "turn/start")}
            self.assertEqual(by_method["thread/start"][0]["model"], "gpt-6.3-astra")
            self.assertEqual(by_method["thread/resume"][0]["model"], "gpt-6.3-astra")
            self.assertEqual(len(by_method["turn/start"]), 2)
            for tp in by_method["turn/start"]:
                self.assertEqual(tp["model"], "gpt-6.3-astra")
                self.assertEqual(tp["effort"], "high")

    def test_run_task_omitted_effort_reads_environment_on_each_call(self) -> None:
        with self._mock_model_server() as (ws_dir, commands, rpc_log):
            with mock.patch.dict(os.environ, {"CODEX_COLLAB_REASONING_EFFORT": "medium"}):
                initial = bridge.run_task(str(ws_dir), "Run tests", task_key="env-effort", quiet=True)
            resumed = bridge.run_task(str(ws_dir), "Run again", task_key="env-effort", quiet=True)
            calls = [json.loads(line) for line in rpc_log.read_text(encoding="utf-8").splitlines()]

        self.assertTrue(initial["ok"])
        self.assertTrue(resumed["ok"])
        self.assertTrue(resumed["threadReused"])
        self.assertEqual([initial["reasoningEffort"], resumed["reasoningEffort"]], ["medium", "high"])
        self.assertEqual(len(commands), 2)
        for cmd, expected in zip(commands, ("medium", "high")):
            overrides = [arg for arg in cmd if arg.startswith("model_reasoning_effort=")]
            self.assertEqual(overrides, [f'model_reasoning_effort="{expected}"'])
        efforts = [call["params"]["effort"] for call in calls if call["method"] == "turn/start"]
        self.assertEqual(efforts, ["medium", "high"])

    def test_run_task_preserves_legacy_positional_arguments_before_optional_model(self) -> None:
        for extra_args, expected_model in (((), "gpt-6.3-astra"), (("6.2 Astra",), "gpt-6.2-astra")):
            with (
                self.subTest(extra_args=extra_args),
                self._mock_model_server() as (ws_dir, commands, rpc_log),
                mock.patch.dict(os.environ, {"CODEX_COLLAB_REASONING_EFFORT": "medium"}),
            ):
                # Keep all twelve legacy arguments positional, including effort in slot five.
                result = bridge.run_task(
                    str(ws_dir), "Run tests", "demo_repo", "run-tests", "low",
                    "thread-legacy", "legacy-key", False, False, 30, 15, True, *extra_args,
                )
                self.assertTrue(result["ok"])
                self.assertEqual(result["model"], expected_model)
                self.assertEqual(result["reasoningEffort"], "low")
                self.assertEqual(result["threadResolution"], "reuse-thread")
                self.assertEqual(result["threadId"], "thread-legacy")
                self.assertEqual(result["taskKey"], "legacy-key")
                self.assertIn(f'model="{expected_model}"', commands[0])
                self.assertIn('model_reasoning_effort="low"', commands[0])
                calls = [json.loads(line) for line in rpc_log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual([call["method"] for call in calls], ["thread/resume", "turn/start"])
                for call in calls:
                    self.assertEqual(call["params"]["model"], expected_model)
                    self.assertEqual(call["params"]["threadId"], "thread-legacy")
                self.assertEqual(calls[1]["params"]["effort"], "low")

    def _check_cli_model_options(
        self, options: list[str], model: str | None, effort: str | None
    ) -> None:
        env = {"CODEX_COLLAB_MODEL": "6.2 Astra", "CODEX_COLLAB_REASONING_EFFORT": "中"}
        with self._mock_model_server() as (ws_dir, commands, rpc_log), mock.patch.dict(os.environ, env):
            argv = [
                "run-task", "--workspace", str(ws_dir), "--prompt", "Run tests",
                "--task-key", "model-options", "--quiet", *options,
            ]
            for reused in (False, True):
                with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(bridge.main(argv), 0)
                result = json.loads(output.getvalue())
                self.assertTrue(result["ok"])
                self.assertIs(result["threadReused"], reused)
                self.assertEqual(result["model"], model)
                self.assertEqual(result["reasoningEffort"], effort)
            calls = [json.loads(line) for line in rpc_log.read_text(encoding="utf-8").splitlines()]

        expected_config = []
        if model is not None:
            expected_config.append(f'model="{model}"')
        if effort is not None:
            expected_config.append(f'model_reasoning_effort="{effort}"')
        self.assertEqual(len(commands), 2)
        for cmd in commands:
            overrides = []
            for index, arg in enumerate(cmd):
                if arg.startswith(("model=", "model_reasoning_effort=")):
                    self.assertEqual(cmd[index - 1], "-c")
                    overrides.append(arg)
            self.assertCountEqual(overrides, expected_config)

        self.assertEqual(
            [call["method"] for call in calls],
            ["thread/start", "turn/start", "thread/resume", "turn/start"],
        )
        for call in calls:
            with self.subTest(method=call["method"]):
                params = call["params"]
                if model is None:
                    self.assertNotIn("model", params)
                else:
                    self.assertEqual(params["model"], model)
                if call["method"] == "turn/start" and effort is not None:
                    self.assertEqual(params["effort"], effort)
                else:
                    self.assertNotIn("effort", params)

    def test_cli_inherit_omits_both_config_overrides_and_rpc_fields(self) -> None:
        self._check_cli_model_options(["--model", "inherit", "--reasoning-effort", "inherit"], None, None)

    def test_cli_omitted_options_use_environment(self) -> None:
        self._check_cli_model_options([], "gpt-6.2-astra", "medium")

    def test_cli_explicit_aliases_override_environment(self) -> None:
        self._check_cli_model_options(
            ["--model", "  GPT  6.3 Astra ", "--reasoning-effort", "极高"], "gpt-6.3-astra", "xhigh"
        )

    def test_cli_model_and_effort_can_inherit_independently(self) -> None:
        self._check_cli_model_options(["--model", "config"], None, "medium")
        self._check_cli_model_options(["--reasoning-effort", "default"], "gpt-6.2-astra", None)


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


class TestAppServerStartupResilience(unittest.TestCase):
    """Verify subprocess cleanup on init timeout, rich timeout diagnostics, and startup retry."""

    def test_init_timeout_cleans_up_hung_subprocess_and_includes_diagnostics(self) -> None:
        mock_server_code = textwrap.dedent(
            """
            import sys, time

            sys.stderr.write("waiting for .sqlite-maintenance.lock\\n")
            sys.stderr.write("replaying WAL checkpoint...\\n")
            sys.stderr.flush()
            time.sleep(30.0)
            """
        )
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "hung_init_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")

            spawned: list[subprocess.Popen[str]] = []
            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                proc = real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]
                spawned.append(proc)
                return proc

            with mock.patch.object(bridge.subprocess, "Popen", side_effect=_fake_popen):
                with self.assertRaises(TimeoutError) as ctx:
                    bridge.AppServerClient(
                        sys.executable,
                        timeout=0.25,
                        startup_retries=0,
                        retry_backoff=0.0,
                        quiet=True,
                    )

            err_msg = str(ctx.exception)
            self.assertEqual(len(spawned), 1)
            proc = spawned[0]
            self.assertIsNotNone(proc.poll(), "Hung subprocess leaked after initialize TimeoutError")
            self.assertTrue(proc.stdin is None or proc.stdin.closed)
            self.assertTrue(proc.stdout is None or proc.stdout.closed)
            self.assertTrue(proc.stderr is None or proc.stderr.closed)
            self.assertIn("initialize", err_msg)
            self.assertIn(f"codex_exe={sys.executable}", err_msg)
            self.assertIn(f"pid={proc.pid}", err_msg)
            self.assertIn("process=running", err_msg)
            self.assertIn("waiting for .sqlite-maintenance.lock", err_msg)
            self.assertIn("replaying WAL checkpoint...", err_msg)

    def test_init_retries_after_cleaning_hung_first_attempt_and_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempt_file = Path(tmp) / "attempt.txt"
            mock_server_code = textwrap.dedent(
                f"""
                import json, os, sys, time

                ATTEMPT_FILE = {str(attempt_file)!r}
                n = int(open(ATTEMPT_FILE, "r", encoding="utf-8").read().strip()) + 1 if os.path.isfile(ATTEMPT_FILE) else 1
                with open(ATTEMPT_FILE, "w", encoding="utf-8") as fh:
                    fh.write(str(n))

                if n == 1:
                    sys.stderr.write("sqlite WAL busy on attempt 1\\n")
                    sys.stderr.flush()
                    time.sleep(30.0)
                    sys.exit(0)

                for raw in sys.stdin:
                    line = raw.strip()
                    if not line:
                        continue
                    msg = json.loads(line)
                    req_id = msg.get("id")
                    method = msg.get("method")
                    if req_id is None:
                        continue
                    if method == "initialize":
                        print(json.dumps({{"id": req_id, "result": {{"serverInfo": {{"name": "mock"}}}}}}), flush=True)
                    elif method == "project/list":
                        print(json.dumps({{"id": req_id, "result": {{"data": [{{"id": "p-retry"}}], "nextCursor": None}}}}), flush=True)
                """
            )
            script_path = Path(tmp) / "retry_init_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")

            spawned: list[subprocess.Popen[str]] = []
            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                proc = real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]
                spawned.append(proc)
                return proc

            err_buf = io.StringIO()
            with mock.patch.object(bridge.subprocess, "Popen", side_effect=_fake_popen), contextlib.redirect_stderr(err_buf):
                with bridge.AppServerClient(
                    sys.executable,
                    timeout=0.3,
                    startup_retries=1,
                    retry_backoff=0.02,
                    quiet=False,
                ) as srv:
                    self.assertEqual(len(spawned), 2)
                    self.assertIsNotNone(spawned[0].poll(), "First hung attempt was not cleaned up before retry")
                    projects = srv.list_projects()

            self.assertEqual(projects, [{"id": "p-retry"}])
            self.assertIsNotNone(spawned[1].poll())
            self.assertIn("retrying", err_buf.getvalue())
            self.assertIn("sqlite WAL busy on attempt 1", err_buf.getvalue())

    def test_resolve_startup_timeout_and_retries_from_args_env_and_defaults(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CODEX_COLLAB_STARTUP_TIMEOUT", "CODEX_COLLAB_STARTUP_RETRIES")
        }
        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertEqual(bridge.resolve_startup_timeout(None), 60.0)
            self.assertEqual(bridge.resolve_startup_retries(None), 1)

            with self.assertRaises(ValueError):
                bridge.resolve_startup_timeout(0)
            with self.assertRaises(ValueError):
                bridge.resolve_startup_timeout(-5)

        with mock.patch.dict(
            os.environ,
            {"CODEX_COLLAB_STARTUP_TIMEOUT": "90.5", "CODEX_COLLAB_STARTUP_RETRIES": "3"},
            clear=False,
        ):
            self.assertEqual(bridge.resolve_startup_timeout(None), 90.5)
            self.assertEqual(bridge.resolve_startup_retries(None), 3)
            self.assertEqual(bridge.resolve_startup_timeout(15), 15.0)
            self.assertEqual(bridge.resolve_startup_retries(0), 0)

        with mock.patch.dict(
            os.environ,
            {"CODEX_COLLAB_STARTUP_TIMEOUT": "bad", "CODEX_COLLAB_STARTUP_RETRIES": "-2"},
            clear=False,
        ):
            self.assertEqual(bridge.resolve_startup_timeout(None), 60.0)
            self.assertEqual(bridge.resolve_startup_retries(None), 1)

    def test_request_timeout_after_init_includes_diagnostics(self) -> None:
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
                if req_id is None:
                    continue
                if method == "initialize":
                    print(json.dumps({"id": req_id, "result": {"serverInfo": {"name": "mock"}}}), flush=True)
                elif method == "project/list":
                    sys.stderr.write("locked while listing projects\\n")
                    sys.stderr.flush()
                    print(json.dumps({"method": "heartbeat/ping", "params": {}}), flush=True)
                    time.sleep(30.0)
            """
        )
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "hung_rpc_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(bridge.subprocess, "Popen", side_effect=_fake_popen):
                with bridge.AppServerClient(
                    sys.executable, timeout=5.0, startup_retries=0, quiet=True
                ) as srv:
                    with self.assertRaises(TimeoutError) as ctx:
                        srv.request("project/list", timeout=0.25)

            err_msg = str(ctx.exception)
            self.assertIn("project/list", err_msg)
            self.assertIn("0.2s", err_msg) if "0.2s" in err_msg else self.assertIn("0.3s", err_msg)
            self.assertIn(f"codex_exe={sys.executable}", err_msg)
            self.assertIn("pid=", err_msg)
            self.assertIn("process=running", err_msg)
            self.assertIn("locked while listing projects", err_msg)

    def test_doctor_and_cli_forward_startup_timeout_and_retries(self) -> None:
        version = {"parsed": "0.178.0", "compatible": True, "warning": None}
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(bridge, "get_codex_home", return_value=tmp),
            mock.patch.object(bridge, "find_codex_exe", return_value=sys.executable),
            mock.patch.object(bridge, "is_codex_desktop_running", return_value=False),
            mock.patch.object(bridge, "_check_codex_version", return_value=version),
            mock.patch.object(bridge, "AppServerClient", autospec=True) as client,
        ):
            server = client.return_value.__enter__.return_value
            server.list_projects.return_value = []
            server.request.return_value = {"data": []}
            report = bridge.run_doctor(startup_timeout=75.0, startup_retries=2)

        client.assert_called_once_with(
            sys.executable, timeout=75.0, startup_retries=2, quiet=True
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["startupTimeout"], 75.0)
        self.assertEqual(report["startupRetries"], 2)

        with mock.patch.object(
            bridge, "run_task", return_value={"ok": True, "exitCode": 0}
        ) as mock_run_task, contextlib.redirect_stdout(io.StringIO()):
            rc = bridge.main(
                [
                    "run-task",
                    "--workspace",
                    "demo_repo",
                    "--prompt",
                    "Run tests",
                    "--startup-timeout",
                    "45",
                    "--startup-retries",
                    "2",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(mock_run_task.call_args.kwargs["startup_timeout"], 45.0)
        self.assertEqual(mock_run_task.call_args.kwargs["startup_retries"], 2)


class TestDefaultGeminiPlanCrossValidation(unittest.TestCase):
    """Verify default independent Gemini plan review and core-conclusion cross-validation."""

    def test_build_task_prompt_includes_gemini_plan_cross_validation_by_default_and_opt_out(self) -> None:
        phrase = "同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）"
        for is_followup in (False, True):
            with self.subTest(is_followup=is_followup):
                prompt = bridge.build_task_prompt(
                    workspace_dir="/tmp/demo_repo",
                    project_name="demo_repo",
                    mode="test-and-supplement",
                    user_prompt="Verify discount calculation",
                    is_followup=is_followup,
                )
                self.assertIn(phrase, prompt)
                self.assertIn("4. 对 Gemini 方案的独立审查与核心结论交叉验证", prompt)

        disabled_prompt = bridge.build_task_prompt(
            workspace_dir="/tmp/demo_repo",
            project_name="demo_repo",
            mode="run-tests",
            user_prompt="Run regression only",
            review_plan=False,
        )
        self.assertNotIn(phrase, disabled_prompt)
        self.assertNotIn("4. 对 Gemini 方案的独立审查与核心结论交叉验证", disabled_prompt)

    def test_resolve_plan_review_defaults_env_and_explicit_override(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "CODEX_COLLAB_PLAN_REVIEW"}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertTrue(bridge.resolve_plan_review(None))
            self.assertFalse(bridge.resolve_plan_review(False))

        for raw_false in ("0", "false", "FALSE", "no", "off"):
            with mock.patch.dict(os.environ, {"CODEX_COLLAB_PLAN_REVIEW": raw_false}, clear=False):
                self.assertFalse(bridge.resolve_plan_review(None))
                self.assertTrue(bridge.resolve_plan_review(True))

        for raw_true in ("1", "true", "TRUE", "yes", "on", "invalid"):
            with mock.patch.dict(os.environ, {"CODEX_COLLAB_PLAN_REVIEW": raw_true}, clear=False):
                self.assertTrue(bridge.resolve_plan_review(None))

    def test_run_task_and_cli_inject_plan_cross_validation_and_support_no_plan_review(self) -> None:
        phrase = "同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）"
        with tempfile.TemporaryDirectory() as tmp:
            prompt_log = Path(tmp) / "prompts.jsonl"
            mock_server_code = textwrap.dedent(
                f"""
                import json, sys

                LOG_PATH = {str(prompt_log)!r}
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
                        proj = {{"id": "proj-pr-1", "name": params["name"], "roots": params["roots"]}}
                        print(json.dumps({{"id": req_id, "result": {{"project": proj}}}}), flush=True)
                    elif method == "thread/start":
                        print(json.dumps({{"id": req_id, "result": {{"thread": {{"id": "thr-pr-1"}}}}}}), flush=True)
                    elif method == "thread/resume":
                        print(json.dumps({{"id": req_id, "result": {{"thread": {{"id": params["threadId"]}}}}}}), flush=True)
                    elif method in ("thread/name/set", "thread/metadata/update"):
                        print(json.dumps({{"id": req_id, "result": {{}}}}), flush=True)
                    elif method == "turn/start":
                        tid = params["threadId"]
                        text = params["input"][0]["text"]
                        with open(LOG_PATH, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps({{"prompt": text}}, ensure_ascii=False) + "\\n")
                        print(json.dumps({{"id": req_id, "result": {{"turn": {{"id": "turn-pr"}}}}}}), flush=True)
                        print(json.dumps({{
                            "method": "item/completed",
                            "params": {{
                                "threadId": tid,
                                "item": {{"type": "agentMessage", "phase": "final_answer", "text": "Reviewed and tested."}},
                            }},
                        }}), flush=True)
                        print(json.dumps({{
                            "method": "turn/completed",
                            "params": {{"threadId": tid, "turn": {{"id": "turn-pr", "status": "completed", "error": None}}}},
                        }}), flush=True)
                """
            )
            script_path = Path(tmp) / "mock_pr_server.py"
            script_path.write_text(mock_server_code, encoding="utf-8")
            ws_dir = Path(tmp) / "plan_review_repo"
            ws_dir.mkdir()
            codex_home = Path(tmp) / ".codex"
            codex_home.mkdir()

            real_popen = subprocess.Popen

            def _fake_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[str]:
                return real_popen([sys.executable, str(script_path)], *args, **kwargs)  # type: ignore[arg-type]

            clean_env = {k: v for k, v in os.environ.items() if k != "CODEX_COLLAB_PLAN_REVIEW"}
            with mock.patch.dict(os.environ, clean_env, clear=True), mock.patch.object(
                bridge, "find_codex_exe", return_value=sys.executable
            ), mock.patch.object(
                bridge, "is_codex_desktop_running", return_value=False
            ), mock.patch.object(
                bridge, "get_codex_home", return_value=str(codex_home)
            ), mock.patch.object(
                bridge.subprocess, "Popen", side_effect=_fake_popen
            ):
                out_default = io.StringIO()
                with contextlib.redirect_stdout(out_default):
                    rc1 = bridge.main(
                        [
                            "run-task",
                            "--workspace",
                            str(ws_dir),
                            "--task-key",
                            "pr-default",
                            "--prompt",
                            "Test module A",
                            "--quiet",
                        ]
                    )
                out_disabled = io.StringIO()
                with contextlib.redirect_stdout(out_disabled):
                    rc2 = bridge.main(
                        [
                            "run-task",
                            "--workspace",
                            str(ws_dir),
                            "--task-key",
                            "pr-disabled",
                            "--prompt",
                            "Test module B",
                            "--no-plan-review",
                            "--quiet",
                        ]
                    )

            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            res1 = json.loads(out_default.getvalue())
            res2 = json.loads(out_disabled.getvalue())
            self.assertTrue(res1["planReview"])
            self.assertFalse(res2["planReview"])

            logged = [
                json.loads(line)["prompt"]
                for line in prompt_log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(logged), 2)
            self.assertIn(phrase, logged[0])
            self.assertNotIn(phrase, logged[1])


if __name__ == "__main__":
    unittest.main()
