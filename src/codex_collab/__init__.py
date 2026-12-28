"""Antigravity × Local Codex collaborative testing plugin and cross-platform CLI."""

from .bridge import (
    BRIDGE_VERSION,
    DEFAULT_CODEX_MODEL,
    DEFAULT_CROSS_VALIDATION_INSTRUCTION,
    DEFAULT_PLAN_REVIEW,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_STARTUP_RETRIES,
    DEFAULT_STARTUP_TIMEOUT,
    SUPPORTED_CODEX_CLI_MIN,
    TESTED_CODEX_CLI_RANGE,
    ensure_project,
    find_codex_exe,
    list_bound_sessions,
    run_doctor,
    run_task,
)

__version__ = BRIDGE_VERSION
__all__ = [
    "BRIDGE_VERSION",
    "DEFAULT_CODEX_MODEL",
    "DEFAULT_CROSS_VALIDATION_INSTRUCTION",
    "DEFAULT_PLAN_REVIEW",
    "DEFAULT_REASONING_EFFORT",
    "DEFAULT_STARTUP_RETRIES",
    "DEFAULT_STARTUP_TIMEOUT",
    "SUPPORTED_CODEX_CLI_MIN",
    "TESTED_CODEX_CLI_RANGE",
    "__version__",
    "ensure_project",
    "find_codex_exe",
    "list_bound_sessions",
    "run_doctor",
    "run_task",
]
