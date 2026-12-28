"""Cross-platform bridge for driving local Codex app-server from Antigravity or CLI."""

from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import platform
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


BRIDGE_VERSION = "1.0.5"
SUPPORTED_CODEX_CLI_MIN = "0.177.0"
TESTED_CODEX_CLI_RANGE = ">=0.177.0, <0.180.0"
DEFAULT_CODEX_MODEL = "gpt-6.3-astra"
DEFAULT_REASONING_EFFORT = "high"
DEFAULT_STARTUP_TIMEOUT = 60.0
DEFAULT_STARTUP_RETRIES = 1
DEFAULT_STARTUP_RETRY_BACKOFF = 2.0
DEFAULT_PLAN_REVIEW = True
DEFAULT_CROSS_VALIDATION_INSTRUCTION = (
    "同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）"
)
SESSION_DB_FILENAME = ".antigravity-codex-collab-sessions.sqlite"

_MODEL_ALIASES: dict[str, str] = {
    "6.3 astra": "gpt-6.3-astra",
    "6.3-astra": "gpt-6.3-astra",
    "gpt 6.3 astra": "gpt-6.3-astra",
    "gpt-6.3-astra": "gpt-6.3-astra",
    "6.2 astra": "gpt-6.2-astra",
    "6.2-astra": "gpt-6.2-astra",
    "gpt 6.2 astra": "gpt-6.2-astra",
    "gpt-6.2-astra": "gpt-6.2-astra",
}

_EFFORT_ALIASES: dict[str, str] = {
    "低": "low",
    "中": "medium",
    "高": "high",
    "超高": "xhigh",
    "极高": "xhigh",
    "最高": "max",
}


def normalize_model_name(model: str | None = None) -> str:
    """Resolve Codex model ID with default `gpt-6.3-astra` and friendly alias support."""
    if model is not None and model.strip():
        raw = model.strip()
    else:
        env_val = os.environ.get("CODEX_COLLAB_MODEL", "").strip()
        raw = env_val if env_val else DEFAULT_CODEX_MODEL

    collapsed = " ".join(raw.split())
    lowered = collapsed.lower()
    if lowered in ("inherit", "config", "default"):
        return ""
    return _MODEL_ALIASES.get(lowered, collapsed)


def normalize_reasoning_effort(effort: str | None = None) -> str:
    """Resolve Codex reasoning effort with default `high` and Chinese/English aliases."""
    if effort is not None and effort.strip():
        raw = effort.strip()
    else:
        env_val = os.environ.get("CODEX_COLLAB_REASONING_EFFORT", "").strip()
        raw = env_val if env_val else DEFAULT_REASONING_EFFORT

    collapsed = " ".join(raw.split())
    lowered = collapsed.lower()
    if lowered in ("inherit", "config", "default"):
        return ""
    return _EFFORT_ALIASES.get(collapsed, _EFFORT_ALIASES.get(lowered, lowered))


def resolve_startup_timeout(startup_timeout: float | None = None) -> float:
    """Resolve app-server startup/control RPC timeout in seconds (default 60s)."""
    if startup_timeout is not None:
        val = float(startup_timeout)
        if val <= 0:
            raise ValueError("startup_timeout must be > 0")
        return val
    env_val = os.environ.get("CODEX_COLLAB_STARTUP_TIMEOUT", "").strip()
    if env_val:
        try:
            parsed = float(env_val)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return DEFAULT_STARTUP_TIMEOUT


def resolve_startup_retries(startup_retries: int | None = None) -> int:
    """Resolve app-server startup retry count after cleanup (default 1)."""
    if startup_retries is not None:
        return max(0, int(startup_retries))
    env_val = os.environ.get("CODEX_COLLAB_STARTUP_RETRIES", "").strip()
    if env_val:
        try:
            parsed = int(env_val)
            if parsed >= 0:
                return parsed
        except ValueError:
            pass
    return DEFAULT_STARTUP_RETRIES


def resolve_plan_review(review_plan: bool | None = None) -> bool:
    """Resolve whether Codex must independently review and cross-validate Gemini's plan (default True)."""
    if review_plan is not None:
        return bool(review_plan)
    env_val = os.environ.get("CODEX_COLLAB_PLAN_REVIEW", "").strip().lower()
    if env_val in ("0", "false", "no", "off"):
        return False
    if env_val in ("1", "true", "yes", "on"):
        return True
    return DEFAULT_PLAN_REVIEW

CLIENT_INFO = {
    "name": "antigravity-codex-bridge",
    "title": "Antigravity Codex Bridge",
    "version": BRIDGE_VERSION,
}


class TurnTimeoutError(TimeoutError):
    """Raised when a Codex turn exceeds its idle or explicit total timeout."""

    def __init__(
        self,
        kind: str,
        seconds: float,
        partial_result: dict[str, Any],
        message: str,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.seconds = seconds
        self.partial_result = partial_result


def _log_progress(message: str, quiet: bool = False) -> None:
    """Emit timestamped progress lines to stderr while keeping stdout pure JSON."""
    if quiet:
        return
    try:
        sys.stderr.write(f"[codex-bridge {time.strftime('%H:%M:%S')}] {message}\n")
        sys.stderr.flush()
    except OSError:
        pass


def _truncate_line(text: str, limit: int = 100) -> str:
    """Collapse whitespace to a single line and truncate for concise stderr logs."""
    single = " ".join((text or "").split())
    if len(single) <= limit:
        return single
    return single[: max(1, limit - 3)].rstrip() + "..."


def get_codex_home() -> str:
    """Return the normalized CODEX_HOME directory path."""
    home = os.environ.get("CODEX_HOME") or os.path.join(
        os.path.expanduser("~"), ".codex"
    )
    return os.path.normpath(os.path.abspath(home))


def strip_extended_prefix(path: str) -> str:
    """Remove Windows extended-length path prefix if present."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def normalize_workspace_path(path: str, create_if_missing: bool = True) -> str:
    """Normalize a workspace path to a canonical Windows or POSIX absolute path."""
    cleaned = strip_extended_prefix(path.strip())
    abs_path = os.path.abspath(os.path.expanduser(cleaned))
    if os.name == "nt":
        if len(abs_path) >= 2 and abs_path[1] == ":":
            abs_path = abs_path[0].upper() + abs_path[1:]
        _, tail = os.path.splitdrive(abs_path)
        if tail not in ("\\", "/"):
            abs_path = abs_path.rstrip("\\/")
    else:
        abs_path = abs_path.rstrip("/") or "/"
    if create_if_missing:
        os.makedirs(abs_path, exist_ok=True)
    return abs_path


def norm_compare_path(path: str) -> str:
    """Normalize a path for exact equality comparison across platforms."""
    cleaned = strip_extended_prefix(path.strip())
    expanded = os.path.expanduser(cleaned)
    if os.name == "nt":
        normed = os.path.normcase(os.path.abspath(expanded))
        _, tail = os.path.splitdrive(normed)
        if tail not in ("\\", "/"):
            normed = normed.rstrip("\\/")
        return normed
    return os.path.realpath(os.path.abspath(expanded)).rstrip("/") or "/"


def derive_project_name(workspace_dir: str, project_name: str | None = None) -> str:
    """Return an explicit project name or derive one from the workspace directory."""
    if project_name and project_name.strip():
        return project_name.strip()
    base = os.path.basename(workspace_dir.rstrip("\\/"))
    if base:
        return base
    drive, _ = os.path.splitdrive(workspace_dir)
    return drive.rstrip(":") or "workspace"


def derive_thread_title(user_prompt: str) -> str:
    """Build a concise Codex sidebar title from the first non-empty line."""
    first_line = ""
    for line in user_prompt.splitlines():
        stripped = " ".join(line.strip().split())
        if stripped:
            first_line = stripped
            break
    if not first_line:
        return "[Codex 跑测] 单元测试与完整跑测"
    if len(first_line) > 48:
        first_line = first_line[:45].rstrip() + "..."
    return f"[Codex 跑测] {first_line}"


def _parse_semver(raw: str) -> tuple[int, int, int] | None:
    """Extract the first X.Y.Z semantic version tuple from raw output."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", raw or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _check_codex_version(codex_exe: str) -> dict[str, Any]:
    """Run `codex --version` and compare against SUPPORTED_CODEX_CLI_MIN."""
    min_tuple = _parse_semver(SUPPORTED_CODEX_CLI_MIN) or (0, 177, 0)
    try:
        res = subprocess.run(
            [codex_exe, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            env=build_codex_env(codex_exe),
        )
        raw = (res.stdout or res.stderr or "").strip()
    except Exception as exc:
        return {
            "raw": None,
            "parsed": None,
            "compatible": False,
            "warning": f"Failed to check codex version: {exc}",
        }

    parsed = _parse_semver(raw)
    if parsed is None:
        return {
            "raw": raw or None,
            "parsed": None,
            "compatible": False,
            "warning": f"Unable to parse Codex CLI version from output: {raw!r}",
        }

    version_str = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    if parsed < min_tuple:
        return {
            "raw": raw,
            "parsed": version_str,
            "compatible": False,
            "warning": (
                f"Detected Codex CLI {version_str}, older than minimum supported "
                f"{SUPPORTED_CODEX_CLI_MIN} (tested range: {TESTED_CODEX_CLI_RANGE})."
            ),
        }

    return {
        "raw": raw,
        "parsed": version_str,
        "compatible": True,
        "warning": None,
    }


def _read_codex_path_from_config(codex_home: str) -> str | None:
    """Read CODEX_CLI_PATH from config.toml if configured and present on disk."""
    config_path = os.path.join(codex_home, "config.toml")
    if not os.path.isfile(config_path):
        return None
    try:
        with open(config_path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        if tomllib is not None:
            data = tomllib.loads(raw)
            cli_path = (
                data.get("mcp_servers", {})
                .get("node_repl", {})
                .get("env", {})
                .get("CODEX_CLI_PATH")
            )
            if isinstance(cli_path, str) and os.path.isfile(cli_path):
                return cli_path
        match = re.search(r"""CODEX_CLI_PATH\s*=\s*['"]([^'"]+)['"]""", raw)
        if match and os.path.isfile(match.group(1)):
            return match.group(1)
    except Exception:
        return None
    return None


def _latest_nvm_codex() -> str | None:
    """Locate codex binary inside ~/.nvm/versions/node/*/bin/codex if installed."""
    pattern = os.path.expanduser("~/.nvm/versions/node/*/bin/codex")
    matches = sorted(glob.glob(pattern), reverse=True)
    for path in matches:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def find_codex_exe() -> str:
    """Locate the local codex executable across Windows, macOS, and Linux."""
    env_override = os.environ.get("CODEX_EXE", "").strip()
    if env_override and os.path.isfile(env_override):
        return env_override

    from_config = _read_codex_path_from_config(get_codex_home())
    if from_config:
        return from_config

    candidates_in_path = ("codex.exe", "codex") if sys.platform == "win32" else ("codex",)
    for candidate in candidates_in_path:
        found = shutil.which(candidate)
        if found and os.path.isfile(found):
            return found

    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        win_candidates = [
            os.path.join(local_app, "Programs", "OpenAI", "Codex", "resources", "codex.exe"),
        ]
        for candidate in win_candidates:
            if candidate and os.path.isfile(candidate):
                return candidate

        ps_cmd = (
            "(Get-AppxPackage -Name 'OpenAI.Codex' | "
            "Sort-Object Version -Descending | "
            "Select-Object -First 1).InstallLocation"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            install_loc = res.stdout.strip()
            if install_loc:
                candidate = os.path.join(install_loc, "app", "resources", "codex.exe")
                if os.path.isfile(candidate):
                    return candidate
        except Exception:
            pass

    elif sys.platform == "darwin":
        mac_candidates = [
            "/Applications/Codex.app/Contents/Resources/codex",
            os.path.expanduser("~/Applications/Codex.app/Contents/Resources/codex"),
            "/Applications/ChatGPT.app/Contents/Resources/codex",
            "/opt/homebrew/bin/codex",
            "/usr/local/bin/codex",
            os.path.expanduser("~/.local/bin/codex"),
            os.path.expanduser("~/.npm-global/bin/codex"),
            os.path.expanduser("~/.bun/bin/codex"),
        ]
        for candidate in mac_candidates:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        nvm_codex = _latest_nvm_codex()
        if nvm_codex:
            return nvm_codex

    else:
        linux_candidates = [
            os.path.expanduser("~/.local/bin/codex"),
            "/usr/local/bin/codex",
            "/usr/bin/codex",
            "/snap/bin/codex",
            os.path.expanduser("~/.npm-global/bin/codex"),
            os.path.expanduser("~/.bun/bin/codex"),
        ]
        for candidate in linux_candidates:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        nvm_codex = _latest_nvm_codex()
        if nvm_codex:
            return nvm_codex

    raise FileNotFoundError(
        "Unable to locate Codex CLI executable. Set CODEX_EXE or install OpenAI Codex."
    )


def _read_windows_system_proxies() -> dict[str, str]:
    """Read enabled Windows Internet Settings proxy values for subprocesses."""
    if sys.platform != "win32":
        return {}
    try:
        import winreg

        reg_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if int(enabled) != 1:
                return {}
            raw_server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except Exception:
        return {}

    if not isinstance(raw_server, str) or not raw_server.strip():
        return {}

    def _with_scheme(addr: str) -> str:
        addr = addr.strip()
        return addr if "://" in addr else f"http://{addr}"

    proxies: dict[str, str] = {}
    raw_server = raw_server.strip()
    if "=" in raw_server:
        for part in raw_server.split(";"):
            if "=" not in part:
                continue
            scheme, addr = part.split("=", 1)
            scheme_l = scheme.strip().lower()
            if scheme_l == "http" and addr.strip():
                proxies["HTTP_PROXY"] = _with_scheme(addr)
            elif scheme_l == "https" and addr.strip():
                proxies["HTTPS_PROXY"] = _with_scheme(addr)
    else:
        url = _with_scheme(raw_server)
        proxies["HTTP_PROXY"] = url
        proxies["HTTPS_PROXY"] = url
    return proxies


def _read_macos_system_proxies() -> dict[str, str]:
    """Read enabled macOS system HTTP/HTTPS proxy settings via `scutil --proxy`."""
    if sys.platform != "darwin":
        return {}
    try:
        res = subprocess.run(
            ["scutil", "--proxy"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
        if res.returncode != 0:
            return {}
        text = res.stdout
    except Exception:
        return {}

    values: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\s*([A-Za-z0-9_]+)\s*:\s*(.+?)\s*$", line)
        if match:
            values[match.group(1)] = match.group(2)

    proxies: dict[str, str] = {}
    if values.get("HTTPEnable") == "1" and values.get("HTTPProxy"):
        host = values["HTTPProxy"]
        port = values.get("HTTPPort", "")
        proxies["HTTP_PROXY"] = f"http://{host}:{port}" if port else f"http://{host}"
    if values.get("HTTPSEnable") == "1" and values.get("HTTPSProxy"):
        host = values["HTTPSProxy"]
        port = values.get("HTTPSPort", "")
        proxies["HTTPS_PROXY"] = f"http://{host}:{port}" if port else f"http://{host}"
    return proxies


def _detect_system_proxies() -> dict[str, str]:
    """Detect OS-configured system proxies when proxy env vars are absent."""
    if sys.platform == "win32":
        return _read_windows_system_proxies()
    if sys.platform == "darwin":
        return _read_macos_system_proxies()
    return {}


def build_codex_env(codex_exe: str) -> dict[str, str]:
    """Build subprocess environment with codex binary dir and system proxy."""
    env = os.environ.copy()
    bin_dir = os.path.dirname(os.path.abspath(codex_exe))
    current_path = env.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    if norm_compare_path(bin_dir) not in [norm_compare_path(p) for p in path_parts]:
        env["PATH"] = f"{bin_dir}{os.pathsep}{current_path}" if current_path else bin_dir
    env["PYTHONIOENCODING"] = "utf-8"

    has_proxy_env = any(
        env.get(k)
        for k in (
            "HTTPS_PROXY",
            "https_proxy",
            "HTTP_PROXY",
            "http_proxy",
            "ALL_PROXY",
            "all_proxy",
        )
    )
    if not has_proxy_env:
        proxies = _detect_system_proxies()
        if proxies:
            for key, val in proxies.items():
                env.setdefault(key, val)
            env.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
    return env


def is_codex_desktop_running() -> bool:
    """Return True if the Codex Desktop GUI process is running on this OS."""
    if sys.platform == "win32":
        for image_name in ("ChatGPT.exe", "Codex.exe"):
            try:
                res = subprocess.run(
                    ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/NH"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                )
                if image_name.lower() in res.stdout.lower():
                    return True
            except Exception:
                continue
        return False

    if sys.platform == "darwin":
        for cmd in (["pgrep", "-x", "Codex"], ["pgrep", "-f", "Codex.app/Contents/MacOS"]):
            try:
                res = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=3
                )
                if res.returncode == 0:
                    return True
            except Exception:
                continue
        return False

    try:
        res = subprocess.run(
            ["pgrep", "-x", "codex-desktop"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return res.returncode == 0
    except Exception:
        return False


class AppServerClient:
    """JSON-RPC v2 client for `codex app-server --stdio`."""

    def __init__(
        self,
        codex_exe: str,
        timeout: float | None = None,
        codex_args: list[str] | None = None,
        startup_retries: int | None = None,
        retry_backoff: float = DEFAULT_STARTUP_RETRY_BACKOFF,
        quiet: bool = False,
    ) -> None:
        self.codex_exe = codex_exe
        self.default_timeout = resolve_startup_timeout(timeout)
        self._next_id = 1
        self._proc: subprocess.Popen[str] | None = None
        self._initialized = False
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._pending_messages: collections.deque[dict[str, Any]] = collections.deque()
        self._stderr_lock = threading.Lock()
        self._stderr_lines: list[str] = []

        cmd = [codex_exe, *(codex_args or []), "app-server", "--stdio"]
        env = build_codex_env(codex_exe)
        total_attempts = 1 + resolve_startup_retries(startup_retries)
        for attempt in range(1, total_attempts + 1):
            try:
                self._spawn_once(cmd, env)
                return
            except (TimeoutError, RuntimeError) as exc:
                self.close()
                if attempt >= total_attempts:
                    raise
                _log_progress(
                    f"app-server startup attempt {attempt}/{total_attempts} failed ({exc}); "
                    f"retrying in {retry_backoff:.1f}s...",
                    quiet=quiet,
                )
                if retry_backoff > 0:
                    time.sleep(retry_backoff)
            except BaseException:
                self.close()
                raise

    def _spawn_once(self, cmd: list[str], env: dict[str, str]) -> None:
        lines_q: queue.Queue[str | None] = queue.Queue()
        stderr_buf: list[str] = []
        self._next_id = 1
        self._initialized = False
        self._lines = lines_q
        self._pending_messages = collections.deque()
        with self._stderr_lock:
            self._stderr_lines = stderr_buf

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        self._proc = proc
        self._stdout_thread = threading.Thread(
            target=self._pump_stream,
            args=(proc.stdout, lines_q),
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._pump_stderr,
            args=(proc.stderr, stderr_buf, self._stderr_lock),
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()
        self._initialize()
        self._initialized = True

    @staticmethod
    def _pump_stream(stream: Any, out_queue: queue.Queue[str | None]) -> None:
        try:
            for line in iter(stream.readline, ""):
                out_queue.put(line)
        except OSError:
            pass
        finally:
            out_queue.put(None)

    @staticmethod
    def _pump_stderr(
        stream: Any, out_lines: list[str], lock: threading.Lock
    ) -> None:
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                with lock:
                    out_lines.append(line.rstrip("\r\n"))
                    if len(out_lines) > 100:
                        out_lines.pop(0)
        except OSError:
            pass

    def _stderr_tail(self, max_lines: int = 10) -> str:
        with self._stderr_lock:
            return "\n".join(self._stderr_lines[-max_lines:])

    def _format_diag(self, waited_seconds: float | None = None) -> str:
        proc = self._proc
        pid = proc.pid if proc is not None else None
        if proc is None:
            proc_state = "not-started"
        else:
            rc = proc.poll()
            proc_state = "running" if rc is None else f"exited({rc})"
        tail = self._stderr_tail(10)
        parts: list[str] = []
        if waited_seconds is not None:
            parts.append(f"waited={waited_seconds:.1f}s")
        parts.append(f"codex_exe={self.codex_exe}")
        parts.append(f"pid={pid}")
        parts.append(f"process={proc_state}")
        parts.append(f"stderr_tail={tail if tail else '<empty>'}")
        return ", ".join(parts)

    def _send(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("app-server stdin is closed")
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _try_read_message(
        self, timeout: float, method_context: str
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                raw_line = self._lines.get(timeout=remaining)
            except queue.Empty:
                return None

            if raw_line is None:
                raise RuntimeError(
                    f"codex app-server exited unexpectedly during '{method_context}' "
                    f"({self._format_diag()})"
                )

            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    def _read_message(self, timeout: float, method_context: str) -> dict[str, Any]:
        msg = self._try_read_message(timeout, method_context)
        if msg is None:
            raise TimeoutError(
                f"Timed out waiting for app-server message during '{method_context}' "
                f"({self._format_diag(timeout)})"
            )
        return msg

    def _reply_server_request(self, msg: dict[str, Any]) -> None:
        if "id" in msg and "method" in msg:
            self._send(
                {
                    "id": msg["id"],
                    "error": {"code": -32601, "message": "Non-interactive bridge"},
                }
            )

    def _initialize(self) -> None:
        self.request(
            "initialize",
            {
                "clientInfo": CLIENT_INFO,
                "capabilities": {"experimentalApi": True},
            },
            timeout=self.default_timeout,
        )
        self._send({"method": "initialized"})

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

        effective_timeout = (
            timeout if (timeout is not None and timeout > 0) else self.default_timeout
        )
        deadline = time.monotonic() + effective_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {effective_timeout:.1f}s waiting for "
                    f"app-server response to '{method}' ({self._format_diag(effective_timeout)})"
                )
            msg = self._try_read_message(remaining, method)
            if msg is None:
                raise TimeoutError(
                    f"Timed out after {effective_timeout:.1f}s waiting for "
                    f"app-server response to '{method}' ({self._format_diag(effective_timeout)})"
                )
            if msg.get("id") != req_id:
                if "id" in msg and "method" in msg:
                    self._reply_server_request(msg)
                else:
                    self._pending_messages.append(msg)
                continue
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                raise RuntimeError(
                    f"app-server '{method}' failed: {json.dumps(err, ensure_ascii=False)}"
                )
            return msg.get("result")

    def list_projects(self) -> list[dict[str, Any]]:
        projects: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 200}
            if cursor is not None:
                params["cursor"] = cursor
            result = self.request("project/list", params) or {}
            projects.extend(result.get("data") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return projects

    def create_project(
        self, name: str, root_path: str, idempotency_key: str
    ) -> dict[str, Any]:
        result = self.request(
            "project/create",
            {
                "idempotencyKey": idempotency_key,
                "name": name,
                "roots": [{"path": root_path}],
            },
        )
        return result["project"]

    def update_project(
        self,
        project_id: str,
        roots: list[str] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"projectId": project_id}
        if roots is not None:
            params["roots"] = [{"path": p} for p in roots]
        if name is not None:
            params["name"] = name
        result = self.request("project/update", params)
        return result["project"]

    def delete_project(self, project_id: str) -> Any:
        return self.request("project/delete", {"projectId": project_id})

    def delete_thread(self, thread_id: str) -> Any:
        return self.request("thread/delete", {"threadId": thread_id})

    def assign_thread_project(self, thread_id: str, project_id: str) -> Any:
        return self.request(
            "thread/metadata/update",
            {
                "threadId": thread_id,
                "projectId": project_id,
            },
        )

    def start_thread(
        self, cwd: str, project_id: str | None, model: str = ""
    ) -> str:
        params: dict[str, Any] = {
            "cwd": cwd,
            "approvalPolicy": "never",
            "sandbox": "workspace-write",
            "threadSource": "user",
        }
        if project_id:
            params["projectId"] = project_id
        if model:
            params["model"] = model
        result = self.request("thread/start", params)
        return result["thread"]["id"]

    def resume_thread(
        self, thread_id: str, cwd: str, model: str = ""
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "threadId": thread_id,
            "cwd": cwd,
            "approvalPolicy": "never",
            "sandbox": "workspace-write",
        }
        if model:
            params["model"] = model
        res = self.request("thread/resume", params)
        if isinstance(res, dict) and isinstance(res.get("thread"), dict):
            return res["thread"]
        return {"id": thread_id}

    def find_latest_bridge_thread(self, cwd: str) -> dict[str, Any] | None:
        target = norm_compare_path(cwd)
        res = self.request("thread/list", {"archived": False, "limit": 50}) or {}
        for item in res.get("data") or []:
            if not isinstance(item, dict):
                continue
            item_cwd = item.get("cwd")
            if not isinstance(item_cwd, str) or not item_cwd:
                continue
            if norm_compare_path(item_cwd) != target:
                continue
            originator = item.get("originator")
            name = str(item.get("name") or "")
            if originator == CLIENT_INFO["name"] or name.startswith("[Codex 跑测]"):
                return item
        return None

    def set_thread_name(self, thread_id: str, name: str) -> Any:
        return self.request("thread/name/set", {"threadId": thread_id, "name": name})

    def run_turn(
        self,
        thread_id: str,
        cwd: str,
        prompt: str,
        effort: str,
        timeout: float = 0,
        idle_timeout: float = 1800,
        quiet: bool = False,
        model: str = "",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "threadId": thread_id,
            "cwd": cwd,
            "approvalPolicy": "never",
            "input": [{"type": "text", "text": prompt, "text_elements": []}],
        }
        if model:
            params["model"] = model
        if effort:
            params["effort"] = effort
        self.request("turn/start", params)
        _log_progress(
            f"turn started on thread {thread_id} "
            f"(model={model or 'config'}, effort={effort or 'config'})",
            quiet=quiet,
        )

        commands_executed: list[dict[str, Any]] = []
        files_changed: list[str] = []
        last_agent_text = ""
        final_answer_text = ""
        turn_status = "inProgress"
        turn_error: Any = None

        start_mono = time.monotonic()
        last_activity = start_mono
        last_heartbeat = start_mono

        def _partial() -> dict[str, Any]:
            return {
                "commandsExecuted": commands_executed,
                "filesChanged": files_changed,
                "summary": (final_answer_text or last_agent_text).strip(),
            }

        while True:
            if self._pending_messages:
                msg = self._pending_messages.popleft()
                now = time.monotonic()
                last_activity = now
            else:
                now = time.monotonic()
                total_deadline = (
                    start_mono + timeout if timeout and timeout > 0 else None
                )
                idle_deadline = (
                    last_activity + idle_timeout
                    if idle_timeout and idle_timeout > 0
                    else None
                )

                if total_deadline is not None and now >= total_deadline:
                    raise TurnTimeoutError(
                        kind="total",
                        seconds=timeout,
                        partial_result=_partial(),
                        message=(
                            f"Codex turn exceeded explicit total timeout of "
                            f"{timeout}s on thread {thread_id}"
                        ),
                    )
                if idle_deadline is not None and now >= idle_deadline:
                    raise TurnTimeoutError(
                        kind="idle",
                        seconds=idle_timeout,
                        partial_result=_partial(),
                        message=(
                            f"Codex turn had no app-server activity for "
                            f"{idle_timeout}s on thread {thread_id}"
                        ),
                    )

                poll_slice = 30.0
                if total_deadline is not None:
                    poll_slice = min(poll_slice, total_deadline - now)
                if idle_deadline is not None:
                    poll_slice = min(poll_slice, idle_deadline - now)

                msg = self._try_read_message(poll_slice, "turn/completed")
                now = time.monotonic()
                if msg is None:
                    if not quiet and (now - last_heartbeat) >= 60.0:
                        _log_progress(
                            f"waiting for Codex turn completion "
                            f"({int(now - start_mono)}s elapsed, "
                            f"commands={len(commands_executed)}, "
                            f"files={len(files_changed)})...",
                            quiet=quiet,
                        )
                        last_heartbeat = now
                    continue
                last_activity = now

            if "id" in msg and "method" in msg:
                self._reply_server_request(msg)
                continue

            method = msg.get("method")
            ev_params = msg.get("params") or {}
            if not method or ev_params.get("threadId") != thread_id:
                continue

            if method == "item/started":
                item = ev_params.get("item") or {}
                if item.get("type") == "commandExecution":
                    _log_progress(
                        f"running command: {_truncate_line(item.get('command', ''))}",
                        quiet=quiet,
                    )
                    last_heartbeat = now
            elif method == "item/completed":
                item = ev_params.get("item") or {}
                itype = item.get("type")
                if itype == "commandExecution":
                    cmd_str = item.get("command", "")
                    exit_code = item.get("exitCode")
                    commands_executed.append(
                        {
                            "command": cmd_str,
                            "exitCode": exit_code,
                            "status": item.get("status", ""),
                        }
                    )
                    _log_progress(
                        f"command completed (exit={exit_code}): {_truncate_line(cmd_str)}",
                        quiet=quiet,
                    )
                    last_heartbeat = now
                elif itype == "fileChange":
                    newly_changed: list[str] = []
                    for change in item.get("changes") or []:
                        path = change.get("path")
                        if isinstance(path, str):
                            newly_changed.append(path)
                            if path not in files_changed:
                                files_changed.append(path)
                    if newly_changed:
                        _log_progress(
                            f"files changed: {_truncate_line(', '.join(newly_changed), 120)}",
                            quiet=quiet,
                        )
                        last_heartbeat = now
                elif itype == "agentMessage":
                    text = item.get("text", "")
                    if isinstance(text, str) and text:
                        last_agent_text = text
                        phase = item.get("phase") or "message"
                        if phase == "final_answer":
                            final_answer_text = text
                        first_line = next(
                            (ln.strip() for ln in text.splitlines() if ln.strip()),
                            "",
                        )
                        _log_progress(
                            f"agent message ({phase}): {_truncate_line(first_line)}",
                            quiet=quiet,
                        )
                        last_heartbeat = now
            elif method == "turn/completed":
                turn = ev_params.get("turn") or {}
                turn_status = turn.get("status", "")
                turn_error = turn.get("error")
                _log_progress(
                    f"turn completed with status={turn_status} "
                    f"({int(time.monotonic() - start_mono)}s)",
                    quiet=quiet,
                )
                break
            else:
                if not quiet and (now - last_heartbeat) >= 30.0:
                    _log_progress(
                        f"Codex active ({int(now - start_mono)}s elapsed, "
                        f"event={method}, commands={len(commands_executed)}, "
                        f"files={len(files_changed)})",
                        quiet=quiet,
                    )
                    last_heartbeat = now

        return {
            "status": turn_status,
            "error": turn_error,
            "commandsExecuted": commands_executed,
            "filesChanged": files_changed,
            "summary": (final_answer_text or last_agent_text).strip(),
        }

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        grace_wait = 5.0 if self._initialized else 0.5
        term_wait = 2.0 if self._initialized else 1.0
        try:
            proc.wait(timeout=grace_wait)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=term_wait)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream and not stream.closed:
                    stream.close()
            except OSError:
                pass

    def __enter__(self) -> AppServerClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _validate_global_state_schema(conn: sqlite3.Connection) -> bool:
    """Verify `.codex-global-state.sqlite` has the expected `settings(scope, key, value)` schema."""
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='settings'"
        ).fetchone()
        if not tbl:
            return False
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(settings)").fetchall()
            if len(row) > 1
        }
        return {"scope", "key", "value"}.issubset(cols)
    except sqlite3.Error:
        return False


def _load_json_setting(
    cur: sqlite3.Cursor, scope: str, key: str, default: Any
) -> Any:
    row = cur.execute(
        "SELECT value FROM settings WHERE scope=? AND key=?", (scope, key)
    ).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except (json.JSONDecodeError, TypeError):
        return default


def _upsert_json_setting(
    cur: sqlite3.Cursor, scope: str, key: str, value: Any
) -> None:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    cur.execute(
        "INSERT INTO settings (scope, key, value) VALUES (?, ?, ?) "
        "ON CONFLICT(scope, key) DO UPDATE SET value=excluded.value",
        (scope, key, encoded),
    )


def _lookup_legacy_id(codex_home: str, app_server_project_id: str) -> str | None:
    """Read-only lookup of Desktop legacy project ID for an app-server project."""
    db_path = os.path.join(codex_home, ".codex-global-state.sqlite")
    if not os.path.isfile(db_path):
        return None
    host_key = f"local:{codex_home}"
    try:
        conn = sqlite3.connect(
            "file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True
        )
        try:
            if not _validate_global_state_schema(conn):
                return None
            cur = conn.cursor()
            by_host = _load_json_setting(
                cur,
                "global",
                "app-server-project-id-by-legacy-project-id-by-host",
                {},
            )
            if not isinstance(by_host, dict):
                return None
            host_map = by_host.get(host_key)
            if not isinstance(host_map, dict):
                return None
            return next(
                (k for k, v in host_map.items() if v == app_server_project_id),
                None,
            )
        finally:
            conn.close()
    except Exception:
        return None


def sync_desktop_global_state(
    codex_home: str,
    app_server_project_id: str,
    project_name: str,
    root_paths: list[str],
    preferred_legacy_id: str | None = None,
    thread_id: str | None = None,
) -> tuple[str | None, str | None]:
    """Sync project and thread membership into Codex Desktop's SQLite store.

    Returns `(legacy_id, warning)`. Never raises on schema/database drift so
    core `ensure-project` and `run-task` operations keep working across Codex upgrades.
    """
    db_path = os.path.join(codex_home, ".codex-global-state.sqlite")
    fallback_id = preferred_legacy_id or str(uuid.uuid4())
    clean_roots = [
        normalize_workspace_path(r, create_if_missing=False) for r in root_paths
    ]
    now_ms = int(time.time() * 1000)

    if not os.path.isfile(db_path):
        return fallback_id, None

    host_key = f"local:{codex_home}"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(db_path, timeout=10.0)
        if not _validate_global_state_schema(conn):
            return (
                fallback_id,
                "Skipped Codex Desktop sidebar sync: `.codex-global-state.sqlite` "
                "schema changed (missing expected `settings(scope, key, value)` table).",
            )

        with conn:
            cur = conn.cursor()
            by_host = _load_json_setting(
                cur,
                "global",
                "app-server-project-id-by-legacy-project-id-by-host",
                {},
            )
            if not isinstance(by_host, dict):
                by_host = {}
            host_map = by_host.get(host_key)
            if not isinstance(host_map, dict):
                host_map = {}
                by_host[host_key] = host_map

            legacy_id = next(
                (k for k, v in host_map.items() if v == app_server_project_id),
                None,
            )
            if not legacy_id:
                legacy_id = fallback_id
                host_map[legacy_id] = app_server_project_id
                _upsert_json_setting(
                    cur,
                    "global",
                    "app-server-project-id-by-legacy-project-id-by-host",
                    by_host,
                )

            local_projects = _load_json_setting(cur, "global", "local-projects", {})
            if isinstance(local_projects, dict):
                existing_entry = local_projects.get(legacy_id)
                created_at = (
                    existing_entry.get("createdAt", now_ms)
                    if isinstance(existing_entry, dict)
                    else now_ms
                )
                local_projects[legacy_id] = {
                    "id": legacy_id,
                    "name": project_name,
                    "rootPaths": clean_roots,
                    "createdAt": created_at,
                    "updatedAt": now_ms,
                }
                _upsert_json_setting(cur, "global", "local-projects", local_projects)

            project_order = _load_json_setting(cur, "global", "project-order", [])
            if isinstance(project_order, list) and legacy_id not in project_order:
                project_order.insert(0, legacy_id)
                _upsert_json_setting(cur, "global", "project-order", project_order)

            sidebar_rows = cur.execute(
                "SELECT scope, value FROM settings WHERE key='unified-sidebar-project-order-v1'"
            ).fetchall()
            sidebar_item = f"codex:project:{legacy_id}"
            for scope, raw_val in sidebar_rows:
                try:
                    order_list = json.loads(raw_val)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(order_list, list) and sidebar_item not in order_list:
                    order_list.insert(0, sidebar_item)
                    _upsert_json_setting(
                        cur, scope, "unified-sidebar-project-order-v1", order_list
                    )

            if thread_id:
                assignments = _load_json_setting(
                    cur, "global", "thread-project-assignments", {}
                )
                if isinstance(assignments, dict):
                    assignments[thread_id] = {
                        "projectKind": "local",
                        "projectId": legacy_id,
                    }
                    _upsert_json_setting(
                        cur, "global", "thread-project-assignments", assignments
                    )

                memberships = _load_json_setting(
                    cur, "global", "thread-project-membership-host-ids", {}
                )
                if isinstance(memberships, dict):
                    memberships[thread_id] = "local"
                    _upsert_json_setting(
                        cur, "global", "thread-project-membership-host-ids", memberships
                    )

            return legacy_id, None
    except Exception as exc:
        return fallback_id, f"Codex Desktop sidebar sync degraded safely: {exc}"
    finally:
        if conn is not None:
            conn.close()


def _match_existing_project(
    projects: list[dict[str, Any]], workspace_dir: str, project_name: str
) -> dict[str, Any] | None:
    """Match an existing Codex project by exact name or exact root path (no prefix matching)."""
    target_name = project_name.lower()
    target_path = norm_compare_path(workspace_dir)

    for proj in projects:
        if proj.get("name", "").lower() == target_name:
            return proj

    for proj in projects:
        for root in proj.get("roots") or []:
            root_path = root.get("path", "")
            if root_path and norm_compare_path(root_path) == target_path:
                return proj

    return None


def ensure_project(
    workspace_dir: str,
    project_name: str | None = None,
    client: AppServerClient | None = None,
    startup_timeout: float | None = None,
    startup_retries: int | None = None,
) -> dict[str, Any]:
    """Find or create a Codex project matching workspace_dir and project_name."""
    norm_ws = normalize_workspace_path(workspace_dir, create_if_missing=True)
    has_explicit_name = bool(project_name and project_name.strip())
    resolved_name = derive_project_name(norm_ws, project_name)
    codex_home = get_codex_home()
    desktop_running = is_codex_desktop_running()

    def _run_with_client(srv: AppServerClient) -> dict[str, Any]:
        projects = srv.list_projects()
        matched = _match_existing_project(projects, norm_ws, resolved_name)
        preferred_legacy_id: str | None = None
        created = False
        live_desktop_registered = False
        desktop_restart_required = False
        warnings: list[str] = []

        if matched is not None:
            existing_roots = [
                strip_extended_prefix(r.get("path", ""))
                for r in (matched.get("roots") or [])
                if r.get("path")
            ]
            has_root = any(
                norm_compare_path(r) == norm_compare_path(norm_ws)
                for r in existing_roots
            )
            if not has_root:
                matched = srv.update_project(
                    matched["id"], roots=existing_roots + [norm_ws]
                )
        else:
            if desktop_running:
                try:
                    subprocess.Popen(
                        [srv.codex_exe, "app", norm_ws],
                        env=build_codex_env(srv.codex_exe),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except OSError:
                    pass

                poll_deadline = time.monotonic() + 6.0
                while time.monotonic() < poll_deadline:
                    time.sleep(0.6)
                    projects = srv.list_projects()
                    matched = _match_existing_project(projects, norm_ws, resolved_name)
                    if matched is not None:
                        live_desktop_registered = True
                        created = True
                        if has_explicit_name and matched.get("name") != resolved_name:
                            matched = srv.update_project(
                                matched["id"], name=resolved_name
                            )
                        break

            if matched is None:
                preferred_legacy_id = str(uuid.uuid4())
                matched = srv.create_project(
                    resolved_name, norm_ws, preferred_legacy_id
                )
                created = True
                desktop_restart_required = desktop_running

        root_paths = [
            strip_extended_prefix(r.get("path", ""))
            for r in (matched.get("roots") or [])
            if r.get("path")
        ]

        if desktop_running and not desktop_restart_required:
            legacy_id = _lookup_legacy_id(codex_home, matched["id"])
        else:
            legacy_id, sync_warn = sync_desktop_global_state(
                codex_home=codex_home,
                app_server_project_id=matched["id"],
                project_name=matched["name"],
                root_paths=root_paths or [norm_ws],
                preferred_legacy_id=preferred_legacy_id,
            )
            if sync_warn:
                warnings.append(sync_warn)

        info: dict[str, Any] = {
            "id": matched["id"],
            "legacyId": legacy_id,
            "name": matched["name"],
            "workspace": norm_ws,
            "roots": [
                normalize_workspace_path(r, False) for r in (root_paths or [norm_ws])
            ],
            "created": created,
            "liveDesktopRegistered": live_desktop_registered,
            "desktopRestartRequired": desktop_restart_required,
        }
        if warnings:
            info["warnings"] = warnings
        return info

    if client is not None:
        return _run_with_client(client)

    codex_exe = find_codex_exe()
    with AppServerClient(
        codex_exe, timeout=startup_timeout, startup_retries=startup_retries
    ) as srv:
        return _run_with_client(srv)


def _get_effective_task_key(task_key: str | None) -> str | None:
    """Return explicit task_key or fallback CODEX_COLLAB_TASK_KEY env var."""
    raw = task_key if task_key is not None else os.environ.get("CODEX_COLLAB_TASK_KEY")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _get_ambient_conversation_id() -> str | None:
    """Return ambient Antigravity conversation ID for automatic derived-turn continuity."""
    for env_key in (
        "CODEX_COLLAB_CONVERSATION_ID",
        "ANTIGRAVITY_ROOT_CONVERSATION_ID",
        "ANTIGRAVITY_CONVERSATION_ID",
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    return None


def _ensure_session_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_sessions (
            workspace_key TEXT NOT NULL,
            workspace_path TEXT NOT NULL,
            scope_kind TEXT NOT NULL,
            scope_key TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            thread_title TEXT,
            project_id TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (workspace_key, scope_kind, scope_key)
        )
        """
    )


def lookup_bound_session(
    codex_home: str, workspace_dir: str, scope_kind: str, scope_key: str
) -> dict[str, Any] | None:
    """Look up a previously bound Codex thread for (workspace, scope_kind, scope_key)."""
    db_path = os.path.join(codex_home, SESSION_DB_FILENAME)
    if not os.path.isfile(db_path):
        return None
    ws_key = norm_compare_path(workspace_dir)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            "file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True
        )
        row = conn.execute(
            """
            SELECT thread_id, thread_title, project_id, created_at, updated_at
            FROM task_sessions
            WHERE workspace_key = ? AND scope_kind = ? AND scope_key = ?
            """,
            (ws_key, scope_kind, scope_key),
        ).fetchone()
        if not row:
            return None
        return {
            "threadId": row[0],
            "threadTitle": row[1],
            "projectId": row[2],
            "createdAt": row[3],
            "updatedAt": row[4],
        }
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()


def record_bound_session(
    codex_home: str,
    workspace_dir: str,
    thread_id: str,
    thread_title: str | None,
    project_id: str | None,
    task_key: str | None = None,
    conversation_id: str | None = None,
) -> str | None:
    """Persist Codex thread bindings for task-key, ambient conversation, and workspace latest."""
    ws_norm = normalize_workspace_path(workspace_dir, create_if_missing=False)
    ws_key = norm_compare_path(ws_norm)
    now_ts = int(time.time())
    db_path = os.path.join(codex_home, SESSION_DB_FILENAME)
    scopes: list[tuple[str, str]] = [("latest", "latest")]
    if task_key:
        scopes.append(("task", task_key))
    if conversation_id:
        scopes.append(("conversation", conversation_id))

    conn: sqlite3.Connection | None = None
    try:
        os.makedirs(codex_home, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=10.0)
        with conn:
            _ensure_session_db(conn)
            for scope_kind, scope_key in scopes:
                conn.execute(
                    """
                    INSERT INTO task_sessions (
                        workspace_key, workspace_path, scope_kind, scope_key,
                        thread_id, thread_title, project_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(workspace_key, scope_kind, scope_key) DO UPDATE SET
                        workspace_path = excluded.workspace_path,
                        thread_id = excluded.thread_id,
                        thread_title = CASE
                            WHEN task_sessions.thread_id = excluded.thread_id
                                 AND (excluded.thread_title IS NULL OR excluded.thread_title = '')
                            THEN task_sessions.thread_title
                            ELSE excluded.thread_title
                        END,
                        project_id = COALESCE(excluded.project_id, task_sessions.project_id),
                        created_at = CASE
                            WHEN task_sessions.thread_id = excluded.thread_id
                            THEN task_sessions.created_at
                            ELSE excluded.created_at
                        END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ws_key,
                        ws_norm,
                        scope_kind,
                        scope_key,
                        thread_id,
                        thread_title,
                        project_id,
                        now_ts,
                        now_ts,
                    ),
                )
        return None
    except Exception as exc:
        return f"Non-fatal session binding persistence failure: {exc}"
    finally:
        if conn is not None:
            conn.close()


def list_bound_sessions(
    codex_home: str, workspace_dir: str | None = None
) -> list[dict[str, Any]]:
    """List persisted task/conversation-to-Codex-thread bindings."""
    db_path = os.path.join(codex_home, SESSION_DB_FILENAME)
    if not os.path.isfile(db_path):
        return []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            "file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True
        )
        if workspace_dir:
            ws_key = norm_compare_path(workspace_dir)
            rows = conn.execute(
                """
                SELECT workspace_path, scope_kind, scope_key, thread_id,
                       thread_title, project_id, created_at, updated_at
                FROM task_sessions
                WHERE workspace_key = ?
                ORDER BY updated_at DESC
                """,
                (ws_key,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT workspace_path, scope_kind, scope_key, thread_id,
                       thread_title, project_id, created_at, updated_at
                FROM task_sessions
                ORDER BY updated_at DESC
                """
            ).fetchall()
        return [
            {
                "workspace": r[0],
                "scopeKind": r[1],
                "scopeKey": r[2],
                "threadId": r[3],
                "threadTitle": r[4],
                "projectId": r[5],
                "createdAt": r[6],
                "updatedAt": r[7],
            }
            for r in rows
        ]
    except Exception:
        return []
    finally:
        if conn is not None:
            conn.close()


def build_task_prompt(
    workspace_dir: str,
    project_name: str,
    mode: str,
    user_prompt: str,
    is_followup: bool = False,
    review_plan: bool = DEFAULT_PLAN_REVIEW,
) -> str:
    """Wrap the caller's prompt with role boundaries, cross-validation, and reporting requirements."""
    mode_instructions = {
        "test-and-supplement": (
            "1. 检查当前工作区已有实现代码与测试文件，识别缺失的边界条件、异常分支与回归场景。\n"
            "2. 补充或完善单元测试用例。\n"
            "3. 运行完整的测试套件并验证全部通过。"
        ),
        "run-tests": (
            "1. 识别当前工作区适用的测试框架与完整测试命令。\n"
            "2. 执行完整测试套件，不要擅自修改业务代码。"
        ),
        "supplement-tests": (
            "1. 重点审查业务代码中的输入校验、边界值与异常分支，补充高质量单元测试。\n"
            "2. 运行新增及已有测试，确保所有测试通过。"
        ),
    }
    task_rules = mode_instructions[mode]
    if review_plan:
        task_rules = (
            f"{task_rules}\n"
            f"- {DEFAULT_CROSS_VALIDATION_INSTRUCTION}（请结合仓库实际代码、边界条件与实测结果给出客观依据）。"
        )
    header = (
        "【Antigravity × 本地 Codex 协同任务（同任务衍生续跑 / 回归）】\n"
        if is_followup
        else "【Antigravity × 本地 Codex 协同任务】\n"
    )
    continuity_line = (
        "- 会话连续性：本回合与前序回合属于同一个跑测任务的衍生子任务，请直接基于当前对话上下文中已掌握的代码结构、已补充单测与前序跑测结果继续推进。\n"
        if is_followup
        else ""
    )
    review_summary_item = (
        "4. 对 Gemini 方案的独立审查与核心结论交叉验证（逐项注明：成立 / 存疑 / 反例，并简述代码或测试依据）。\n"
        if review_plan
        else ""
    )
    return (
        f"{header}"
        f"- 当前项目：{project_name}\n"
        f"- 工作目录：{workspace_dir}\n"
        f"- 执行模式：{mode}\n\n"
        "职责边界：\n"
        f"{continuity_line}"
        "- 方案设计与业务实现代码由 Antigravity（Gemini）主导；除非任务明确要求修复测试代码本身，否则不要擅自重构业务架构。\n"
        "- 如在跑测或方案审查中发现方案假设不成立或业务代码存在真实 Bug，请在总结中明确指出复现条件、报错位置与建议原因，由 Antigravity 修复后复测。\n\n"
        "执行要求：\n"
        f"{task_rules}\n\n"
        "具体任务：\n"
        f"{user_prompt.strip()}\n\n"
        "最终回复请简明列出：\n"
        "1. 执行的完整测试命令与通过/失败统计；\n"
        "2. 新增或修改的测试文件路径；\n"
        "3. 发现的业务代码缺陷或风险点（若无则写“无”）；\n"
        f"{review_summary_item}"
    )


def run_task(
    workspace_dir: str,
    user_prompt: str,
    project_name: str | None = None,
    mode: str = "test-and-supplement",
    reasoning_effort: str | None = None,
    reuse_thread: str | None = None,
    task_key: str | None = None,
    reuse_latest: bool = False,
    new_thread: bool = False,
    timeout: float = 0,
    idle_timeout: float = 1800,
    quiet: bool = False,
    model: str | None = None,
    startup_timeout: float | None = None,
    startup_retries: int | None = None,
    review_plan: bool | None = None,
) -> dict[str, Any]:
    """Ensure the Codex project exists and run a visible interactive turn."""
    codex_exe = find_codex_exe()
    codex_home = get_codex_home()
    norm_ws = normalize_workspace_path(workspace_dir, create_if_missing=True)
    desktop_running = is_codex_desktop_running()
    effective_task_key = _get_effective_task_key(task_key)
    ambient_conv_id = _get_ambient_conversation_id()
    resolved_model = normalize_model_name(model)
    resolved_effort = normalize_reasoning_effort(reasoning_effort)
    resolved_plan_review = resolve_plan_review(review_plan)
    warnings: list[str] = []

    codex_args: list[str] = [
        "-c",
        'approval_policy="never"',
        "-c",
        "mcp_servers.node_repl.enabled=false",
    ]
    if resolved_model:
        codex_args.extend(["-c", f'model="{resolved_model}"'])
    if resolved_effort:
        codex_args.extend(["-c", f'model_reasoning_effort="{resolved_effort}"'])
    if os.name == "nt":
        codex_args.extend(["-c", "features.prefer_mxc=true"])

    timed_out = False
    thread_reused = False
    resolution = "new"
    thread_title: str | None = None

    with AppServerClient(
        codex_exe,
        timeout=startup_timeout,
        codex_args=codex_args,
        startup_retries=startup_retries,
        quiet=quiet,
    ) as srv:
        project_info = ensure_project(norm_ws, project_name, client=srv)
        if project_info.get("warnings"):
            warnings.extend(project_info["warnings"])
        _log_progress(
            f"project ready: {project_info['name']} ({norm_ws})",
            quiet=quiet,
        )

        candidate_id: str | None = None
        saved_title: str | None = None

        if new_thread:
            resolution = "new-forced"
        elif reuse_thread and reuse_thread.strip():
            candidate_id = reuse_thread.strip()
            resolution = "reuse-thread"
        elif effective_task_key:
            bound = lookup_bound_session(codex_home, norm_ws, "task", effective_task_key)
            if bound and bound.get("threadId"):
                candidate_id = str(bound["threadId"])
                saved_title = bound.get("threadTitle")
                resolution = "task-key"
            else:
                resolution = "new-task-key"
        elif reuse_latest:
            bound = lookup_bound_session(codex_home, norm_ws, "latest", "latest")
            if bound and bound.get("threadId"):
                candidate_id = str(bound["threadId"])
                saved_title = bound.get("threadTitle")
                resolution = "reuse-latest"
            else:
                try:
                    latest_remote = srv.find_latest_bridge_thread(norm_ws)
                except Exception as exc:
                    latest_remote = None
                    warnings.append(f"Non-fatal thread/list fallback failure: {exc}")
                if latest_remote and latest_remote.get("id"):
                    candidate_id = str(latest_remote["id"])
                    saved_title = latest_remote.get("name")
                    resolution = "reuse-latest-app-server"
                else:
                    resolution = "new"
        elif ambient_conv_id:
            bound = lookup_bound_session(
                codex_home, norm_ws, "conversation", ambient_conv_id
            )
            if bound and bound.get("threadId"):
                candidate_id = str(bound["threadId"])
                saved_title = bound.get("threadTitle")
                resolution = "conversation-auto"
            else:
                resolution = "new"
        else:
            resolution = "new"

        if candidate_id:
            try:
                resumed_meta = srv.resume_thread(
                    candidate_id, norm_ws, model=resolved_model
                )
                thread_id = str(resumed_meta.get("id") or candidate_id)
                thread_title = resumed_meta.get("name") or saved_title
                thread_reused = True
                _log_progress(
                    f"reusing Codex thread {thread_id} (via {resolution})",
                    quiet=quiet,
                )
            except Exception as exc:
                warnings.append(
                    f"Failed to resume thread {candidate_id} ({resolution}): {exc}; "
                    "falling back to a new thread."
                )
                candidate_id = None
                thread_reused = False
                resolution = "recreated-after-missing"

        if not candidate_id:
            thread_id = srv.start_thread(
                norm_ws, project_info["id"], model=resolved_model
            )
            thread_title = derive_thread_title(user_prompt)
            thread_reused = False
            try:
                srv.set_thread_name(thread_id, thread_title)
            except Exception as exc:
                warnings.append(f"Non-fatal thread/name/set failure: {exc}")
            _log_progress(
                f"started new Codex thread {thread_id} (via {resolution})",
                quiet=quiet,
            )

        try:
            srv.assign_thread_project(thread_id, project_info["id"])
        except Exception as exc:
            warnings.append(f"Non-fatal thread/metadata/update failure: {exc}")

        sess_warn = record_bound_session(
            codex_home=codex_home,
            workspace_dir=norm_ws,
            thread_id=thread_id,
            thread_title=thread_title,
            project_id=project_info["id"],
            task_key=effective_task_key,
            conversation_id=ambient_conv_id,
        )
        if sess_warn:
            warnings.append(sess_warn)

        full_prompt = build_task_prompt(
            norm_ws,
            project_info["name"],
            mode,
            user_prompt,
            is_followup=thread_reused,
            review_plan=resolved_plan_review,
        )

        try:
            turn_res = srv.run_turn(
                thread_id=thread_id,
                cwd=norm_ws,
                prompt=full_prompt,
                effort=resolved_effort,
                timeout=timeout,
                idle_timeout=idle_timeout,
                quiet=quiet,
                model=resolved_model,
            )
        except TurnTimeoutError as exc:
            timed_out = True
            _log_progress(f"turn timed out ({exc.kind}): {exc}", quiet=quiet)
            turn_res = {
                "status": "timedOut",
                "error": {
                    "kind": exc.kind,
                    "timeoutSeconds": exc.seconds,
                    "message": str(exc),
                },
                "commandsExecuted": exc.partial_result.get("commandsExecuted", []),
                "filesChanged": exc.partial_result.get("filesChanged", []),
                "summary": exc.partial_result.get("summary", ""),
            }

        sess_warn_post = record_bound_session(
            codex_home=codex_home,
            workspace_dir=norm_ws,
            thread_id=thread_id,
            thread_title=thread_title,
            project_id=project_info["id"],
            task_key=effective_task_key,
            conversation_id=ambient_conv_id,
        )
        if sess_warn_post:
            warnings.append(sess_warn_post)

    if not desktop_running:
        _, sync_warn = sync_desktop_global_state(
            codex_home=codex_home,
            app_server_project_id=project_info["id"],
            project_name=project_info["name"],
            root_paths=project_info["roots"],
            preferred_legacy_id=project_info.get("legacyId"),
            thread_id=thread_id,
        )
        if sync_warn:
            warnings.append(sync_warn)

    turn_ok = turn_res["status"] == "completed"
    exit_code = 0 if turn_ok else (124 if timed_out else 1)
    result: dict[str, Any] = {
        "ok": turn_ok,
        "project": project_info,
        "threadId": thread_id,
        "threadTitle": thread_title,
        "threadReused": thread_reused,
        "threadResolution": resolution,
        "taskKey": effective_task_key,
        "model": resolved_model or None,
        "reasoningEffort": resolved_effort or None,
        "planReview": resolved_plan_review,
        "exitCode": exit_code,
        "turnStatus": turn_res["status"],
        "commandsExecuted": turn_res["commandsExecuted"],
        "filesChanged": turn_res["filesChanged"],
        "summary": turn_res["summary"],
    }
    if turn_res.get("error") is not None:
        result["turnError"] = turn_res["error"]
    if warnings:
        result["warnings"] = warnings
    return result


def run_doctor(
    startup_timeout: float | None = None,
    startup_retries: int | None = None,
) -> dict[str, Any]:
    """Run read-only environment, Codex CLI version, app-server, and DB schema diagnostics."""
    codex_home = get_codex_home()
    resolved_startup_timeout = resolve_startup_timeout(startup_timeout)
    resolved_startup_retries = resolve_startup_retries(startup_retries)
    db_path = os.path.join(codex_home, ".codex-global-state.sqlite")
    db_exists = os.path.isfile(db_path)
    db_schema_valid = False
    if db_exists:
        try:
            conn = sqlite3.connect(
                "file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True
            )
            try:
                db_schema_valid = _validate_global_state_schema(conn)
            finally:
                conn.close()
        except Exception:
            db_schema_valid = False

    report: dict[str, Any] = {
        "ok": False,
        "bridgeVersion": BRIDGE_VERSION,
        "supportedCodexCliMin": SUPPORTED_CODEX_CLI_MIN,
        "testedCodexCliRange": TESTED_CODEX_CLI_RANGE,
        "defaultModel": DEFAULT_CODEX_MODEL,
        "defaultReasoningEffort": DEFAULT_REASONING_EFFORT,
        "defaultModelAvailable": None,
        "startupTimeout": resolved_startup_timeout,
        "startupRetries": resolved_startup_retries,
        "platform": platform.platform(),
        "pythonVersion": platform.python_version(),
        "codexHome": codex_home,
        "codexExecutable": None,
        "codexVersion": None,
        "versionCompatible": False,
        "versionWarning": None,
        "appServerReachable": False,
        "projectCount": None,
        "desktopRunning": is_codex_desktop_running(),
        "globalStateDbExists": db_exists,
        "globalStateSchemaValid": db_schema_valid,
    }

    try:
        codex_exe = find_codex_exe()
        report["codexExecutable"] = codex_exe
    except FileNotFoundError as exc:
        report["error"] = str(exc)
        return report

    ver = _check_codex_version(codex_exe)
    report["codexVersion"] = ver["parsed"] or ver["raw"]
    report["versionCompatible"] = ver["compatible"]
    report["versionWarning"] = ver["warning"]

    try:
        with AppServerClient(
            codex_exe,
            timeout=resolved_startup_timeout,
            startup_retries=resolved_startup_retries,
            quiet=True,
        ) as srv:
            projects = srv.list_projects()
            try:
                models_res = srv.request("model/list", {}) or {}
                models_data = models_res.get("data")
                if isinstance(models_data, list):
                    report["defaultModelAvailable"] = any(
                        isinstance(m, dict)
                        and (
                            m.get("id") == DEFAULT_CODEX_MODEL
                            or m.get("model") == DEFAULT_CODEX_MODEL
                        )
                        for m in models_data
                    )
            except Exception:
                pass
        report["appServerReachable"] = True
        report["projectCount"] = len(projects)
        report["ok"] = True
    except Exception as exc:
        report["error"] = f"app-server check failed: {exc}"

    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-bridge",
        description="Bridge Antigravity or CLI workflows to local Codex projects for unit testing.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=(
            f"%(prog)s {BRIDGE_VERSION} "
            f"(Codex CLI {SUPPORTED_CODEX_CLI_MIN}+, tested {TESTED_CODEX_CLI_RANGE})"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_startup_args(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--startup-timeout",
            type=float,
            default=None,
            help=(
                f"Timeout in seconds for codex app-server initialize and control RPCs "
                f"(default: {DEFAULT_STARTUP_TIMEOUT:g}, or env CODEX_COLLAB_STARTUP_TIMEOUT)."
            ),
        )
        subparser.add_argument(
            "--startup-retries",
            type=int,
            default=None,
            help=(
                f"Number of retries after cleaning up a hung/failed app-server startup "
                f"(default: {DEFAULT_STARTUP_RETRIES}, or env CODEX_COLLAB_STARTUP_RETRIES)."
            ),
        )

    doctor_p = sub.add_parser(
        "doctor", help="Diagnose local Codex CLI, app-server, and DB schema health."
    )
    _add_startup_args(doctor_p)
    list_proj_p = sub.add_parser(
        "list-projects", help="List projects registered in local Codex."
    )
    _add_startup_args(list_proj_p)
    sessions_p = sub.add_parser(
        "list-sessions",
        help="List persisted test-task/conversation-to-Codex-thread bindings.",
    )
    sessions_p.add_argument(
        "--workspace", help="Optional workspace directory filter."
    )

    ensure_p = sub.add_parser(
        "ensure-project",
        help="Ensure a Codex project with matching name and directory exists.",
    )
    ensure_p.add_argument("--workspace", required=True, help="Workspace directory path.")
    ensure_p.add_argument(
        "--project-name", help="Optional project name (defaults to workspace basename)."
    )
    _add_startup_args(ensure_p)

    run_p = sub.add_parser(
        "run-task",
        help="Run a Codex test/supplement-tests task inside the matching project.",
    )
    run_p.add_argument("--workspace", required=True, help="Workspace directory path.")
    run_p.add_argument(
        "--project-name", help="Optional project name (defaults to workspace basename)."
    )
    prompt_grp = run_p.add_mutually_exclusive_group(required=True)
    prompt_grp.add_argument("--prompt", help="Task prompt text.")
    prompt_grp.add_argument("--prompt-file", help="Path to UTF-8 prompt file.")
    run_p.add_argument(
        "--mode",
        choices=("test-and-supplement", "run-tests", "supplement-tests"),
        default="test-and-supplement",
        help="Execution mode for Codex.",
    )
    run_p.add_argument(
        "--model",
        default=None,
        help=(
            f"Codex model ID or alias (default: {DEFAULT_CODEX_MODEL} / 6.3 Astra; "
            "pass 'inherit' to use config.toml)."
        ),
    )
    run_p.add_argument(
        "--reasoning-effort",
        default=None,
        help=(
            f"Codex reasoning effort (default: {DEFAULT_REASONING_EFFORT} / 高; "
            "supports low/medium/high/xhigh/max/ultra/persistent or 低/中/高/超高; "
            "pass 'inherit' to use config.toml)."
        ),
    )
    run_p.add_argument(
        "--task-key",
        help="Logical test-task key; all derived runs sharing this key in the same workspace automatically reuse the same Codex conversation.",
    )
    thread_grp = run_p.add_mutually_exclusive_group(required=False)
    thread_grp.add_argument(
        "--reuse-thread",
        help="Explicit Codex thread ID to resume for follow-up re-testing.",
    )
    thread_grp.add_argument(
        "--reuse-latest",
        action="store_true",
        help="Reuse the most recent Codex test thread for this workspace.",
    )
    thread_grp.add_argument(
        "--new-thread",
        action="store_true",
        help="Force starting a new Codex conversation even if --task-key or the current Antigravity session has an active thread.",
    )
    run_p.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="Optional hard wall-clock timeout in seconds (0 = unlimited while Codex remains active; default: 0).",
    )
    run_p.add_argument(
        "--idle-timeout",
        type=int,
        default=1800,
        help="Maximum seconds without any Codex app-server event/stream activity before aborting (0 = disable; default: 1800).",
    )
    run_p.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress live progress logs on stderr.",
    )
    run_p.add_argument(
        "--no-plan-review",
        dest="review_plan",
        action="store_false",
        default=None,
        help=(
            "Disable the default instruction to independently review Gemini's plan "
            "and cross-validate its core conclusions (enabled by default; or set "
            "CODEX_COLLAB_PLAN_REVIEW=0)."
        ),
    )
    _add_startup_args(run_p)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        report = run_doctor(
            startup_timeout=args.startup_timeout,
            startup_retries=args.startup_retries,
            review_plan=args.review_plan,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    if args.command == "list-projects":
        codex_exe = find_codex_exe()
        with AppServerClient(
            codex_exe,
            timeout=args.startup_timeout,
            startup_retries=args.startup_retries,
        ) as srv:
            projects = srv.list_projects()
        print(json.dumps({"ok": True, "projects": projects}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "list-sessions":
        sessions = list_bound_sessions(get_codex_home(), args.workspace)
        print(json.dumps({"ok": True, "sessions": sessions}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "ensure-project":
        project_info = ensure_project(
            args.workspace,
            args.project_name,
            startup_timeout=args.startup_timeout,
            startup_retries=args.startup_retries,
            review_plan=args.review_plan,
        )
        print(json.dumps({"ok": True, "project": project_info}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "run-task":
        if args.prompt_file:
            with open(args.prompt_file, "r", encoding="utf-8") as fh:
                prompt_text = fh.read()
        else:
            prompt_text = args.prompt or ""
        result = run_task(
            workspace_dir=args.workspace,
            user_prompt=prompt_text,
            project_name=args.project_name,
            mode=args.mode,
            model=args.model,
            reasoning_effort=args.reasoning_effort,
            reuse_thread=args.reuse_thread,
            task_key=args.task_key,
            reuse_latest=args.reuse_latest,
            new_thread=args.new_thread,
            timeout=args.timeout,
            idle_timeout=args.idle_timeout,
            quiet=args.quiet,
            startup_timeout=args.startup_timeout,
            startup_retries=args.startup_retries,
            review_plan=args.review_plan,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result.get("exitCode", 0 if result["ok"] else 1))

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
