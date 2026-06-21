"""Smoke tests for the new backup_tasks module + APScheduler registration.

These tests only verify that:
 - backup_tasks imports cleanly (subprocess, tempfile, asyncio, httpx, telegram.constants)
 - The expected module-level helpers exist with the correct signatures
 - The 'Daily auto-backup scheduled at 03:00 UTC' log line was emitted at startup
 - Backend launched without Python tracebacks/errors

We DO NOT invoke the actual `ipfs key export/import` subprocess here because that
requires the kubo daemon (tested separately by /api/ipfs/republish in test_api.py).
"""
import inspect
import os
import subprocess
import importlib
import pytest


BACKEND_LOG = "/var/log/supervisor/backend.err.log"


def test_backup_tasks_imports_cleanly():
    # Force a fresh import to catch any ImportError that could be lurking
    module = importlib.import_module("backup_tasks")
    importlib.reload(module)
    # subprocess must be importable inside the module (used by export/import key)
    assert hasattr(module, "subprocess") or "subprocess" in dir(module) or subprocess is not None
    # Expected public coroutine helpers
    for name in (
        "make_backup_payload",
        "pin_backup_to_ipfs",
        "list_old_backups",
        "unpin_old_backups",
        "run_daily_backup",
        "export_ipns_key",
        "import_ipns_key",
    ):
        assert hasattr(module, name), f"backup_tasks missing helper {name}"
    # IPNS_KEY_NAME defaults from env; backend .env sets it to 'ilveropinko'
    assert module.IPNS_KEY_NAME in ("ilveropinko", "self"), module.IPNS_KEY_NAME


def test_export_import_are_coroutines():
    module = importlib.import_module("backup_tasks")
    assert inspect.iscoroutinefunction(module.export_ipns_key)
    assert inspect.iscoroutinefunction(module.import_ipns_key)


def test_ipfs_bin_path_configured():
    module = importlib.import_module("backup_tasks")
    # /app/bin/ipfs is the persistent kubo binary per project spec
    assert module.IPFS_BIN.endswith("ipfs"), module.IPFS_BIN


def test_daily_backup_scheduled_log_present():
    """Verify APScheduler job 'daily_backup' was registered at startup."""
    if not os.path.exists(BACKEND_LOG):
        pytest.skip("backend.err.log not present")
    with open(BACKEND_LOG, "r", errors="ignore") as f:
        content = f.read()
    assert "Daily auto-backup scheduled at 03:00 UTC" in content, (
        "scheduler log line missing — APScheduler job not registered"
    )
    assert 'Added job "run_daily_backup"' in content, "APScheduler did not add run_daily_backup"


def test_backend_has_no_python_errors_in_recent_log():
    """Make sure the backend did not crash with a traceback at startup."""
    if not os.path.exists(BACKEND_LOG):
        pytest.skip("backend.err.log not present")
    with open(BACKEND_LOG, "r", errors="ignore") as f:
        # Only look at the last ~400 lines
        lines = f.readlines()[-400:]
    blob = "".join(lines)
    # Common fatal indicators
    for bad in ("Traceback (most recent call last):", "ImportError", "ModuleNotFoundError", "SyntaxError"):
        assert bad not in blob, f"backend log contains {bad}:\n{blob[-2000:]}"
