"""IPFS / Kubo daemon self-healing bootstrap.

On backend startup this module ensures:
  1. Kubo binary exists at /app/bin/ipfs (downloads it from dist.ipfs.tech if missing)
  2. IPFS repo at /app/.ipfs is initialized
  3. The IPNS key is present (restored from MongoDB backup if missing)
  4. The local kubo daemon is running on 127.0.0.1:5001

This way the IPNS publishing keeps working even after a fresh container
deployment that wiped /app/bin and /app/.ipfs.
"""
import os
import sys
import json
import asyncio
import base64
import logging
import platform
import tarfile
import subprocess
import tempfile
import urllib.request
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

IPFS_BIN = Path(os.environ.get("IPFS_BIN", "/app/bin/ipfs"))
IPFS_PATH = Path(os.environ.get("IPFS_PATH", "/app/.ipfs"))
IPFS_API = os.environ.get("IPFS_API", "http://127.0.0.1:5001")
IPNS_KEY_NAME = os.environ.get("IPNS_KEY_NAME", "self")
KUBO_VERSION = os.environ.get("KUBO_VERSION", "v0.30.0")


def _detect_arch() -> str:
    """Return the kubo download arch suffix for the current platform."""
    m = platform.machine().lower()
    if m in ("aarch64", "arm64"):
        return "linux-arm64"
    if m in ("x86_64", "amd64"):
        return "linux-amd64"
    if m.startswith("arm"):
        return "linux-arm"
    return "linux-amd64"


def _kubo_download_url() -> str:
    arch = _detect_arch()
    return f"https://dist.ipfs.tech/kubo/{KUBO_VERSION}/kubo_{KUBO_VERSION}_{arch}.tar.gz"

_DAEMON_PROC: subprocess.Popen | None = None


def _run_ipfs(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    env = {**os.environ, "IPFS_PATH": str(IPFS_PATH)}
    return subprocess.run(
        [str(IPFS_BIN), *args],
        capture_output=True,
        env=env,
        timeout=timeout,
    )


def _kubo_is_runnable() -> bool:
    """Verify the binary can actually execute on this host's CPU arch."""
    if not IPFS_BIN.exists():
        return False
    try:
        p = subprocess.run([str(IPFS_BIN), "--version"], capture_output=True, timeout=10)
        return p.returncode == 0
    except Exception:
        return False


def _download_kubo() -> None:
    """Download and install the kubo binary into /app/bin/ipfs (correct arch)."""
    url = _kubo_download_url()
    logger.warning("Downloading kubo for %s — %s", platform.machine(), url)
    IPFS_BIN.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        urllib.request.urlretrieve(url, tmp_path)
        with tarfile.open(tmp_path, "r:gz") as tar:
            for member in tar.getmembers():
                if member.name.endswith("/ipfs") and member.isfile():
                    fobj = tar.extractfile(member)
                    if fobj is None:
                        continue
                    IPFS_BIN.write_bytes(fobj.read())
                    IPFS_BIN.chmod(0o755)
                    logger.info("Kubo installed at %s", IPFS_BIN)
                    return
        raise RuntimeError("kubo binary not found in archive")
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass


def _ensure_repo_initialized() -> None:
    if (IPFS_PATH / "config").exists():
        return
    logger.warning("IPFS repo missing — running 'ipfs init'")
    IPFS_PATH.mkdir(parents=True, exist_ok=True)
    p = _run_ipfs(["init"], timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"ipfs init failed: {p.stderr.decode(errors='ignore')}")
    logger.info("ipfs init OK")


def _key_exists() -> bool:
    p = _run_ipfs(["key", "list"], timeout=15)
    if p.returncode != 0:
        return False
    return IPNS_KEY_NAME in p.stdout.decode(errors="ignore").splitlines()


async def _ensure_key_restored(db) -> None:
    if _key_exists():
        return
    logger.warning("IPNS key '%s' missing — attempting restore", IPNS_KEY_NAME)

    # Source 1: env var (preferred — survives DB resets and is portable across envs)
    key_b64_env = os.environ.get("IPNS_KEY_B64", "").strip()
    key_b64 = None
    if key_b64_env:
        key_b64 = key_b64_env
        logger.info("Found IPNS key in env (IPNS_KEY_B64)")
    else:
        # Source 2: MongoDB backup
        doc = await db.system.find_one({"_id": "ipns_key_backup"}, {"_id": 0})
        if doc and doc.get("key_b64"):
            key_b64 = doc["key_b64"]
            logger.info("Found IPNS key in MongoDB backup")

    if not key_b64:
        logger.error(
            "No IPNS key backup available (neither IPNS_KEY_B64 env nor DB doc). "
            "A new IPNS will be generated. Save the current key by calling "
            "POST /api/admin/save_ipns_key on a host where it exists."
        )
        return

    key_bytes = base64.b64decode(key_b64)
    with tempfile.NamedTemporaryFile(suffix=".key", delete=False) as f:
        f.write(key_bytes)
        tmp_path = f.name
    try:
        # remove placeholder same-name key if exists
        _run_ipfs(["key", "rm", IPNS_KEY_NAME], timeout=15)
        p = _run_ipfs(["key", "import", IPNS_KEY_NAME, tmp_path], timeout=30)
        if p.returncode != 0:
            raise RuntimeError(f"ipfs key import failed: {p.stderr.decode(errors='ignore')}")
        logger.info("IPNS key restored: %s", p.stdout.decode(errors="ignore").strip())
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass


async def _daemon_is_up() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.post(f"{IPFS_API}/api/v0/version")
            return r.status_code == 200
    except Exception:
        return False


def _start_daemon() -> None:
    global _DAEMON_PROC
    if _DAEMON_PROC is not None and _DAEMON_PROC.poll() is None:
        return
    logger.info("Starting kubo daemon as child process")
    env = {**os.environ, "IPFS_PATH": str(IPFS_PATH)}
    _DAEMON_PROC = subprocess.Popen(
        [str(IPFS_BIN), "daemon", "--migrate=true"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


async def _wait_daemon_ready(timeout_s: int = 30) -> bool:
    for _ in range(timeout_s):
        if await _daemon_is_up():
            return True
        await asyncio.sleep(1)
    return False


async def ensure_kubo_running(db) -> dict:
    """Idempotent: makes sure Kubo + IPNS are ready. Returns a status dict."""
    status: dict = {"binary": False, "repo": False, "key": False, "daemon": False, "arch": platform.machine()}
    try:
        # 1. Binary — re-download if missing OR if arch mismatch (Exec format error)
        if not _kubo_is_runnable():
            if IPFS_BIN.exists():
                logger.warning("Kubo binary exists but is not runnable on %s — replacing", platform.machine())
                try:
                    IPFS_BIN.unlink()
                except Exception:
                    pass
            await asyncio.get_event_loop().run_in_executor(None, _download_kubo)
        status["binary"] = _kubo_is_runnable()

        # 2. Repo
        await asyncio.get_event_loop().run_in_executor(None, _ensure_repo_initialized)
        status["repo"] = (IPFS_PATH / "config").exists()

        # 3. Daemon
        if not await _daemon_is_up():
            await asyncio.get_event_loop().run_in_executor(None, _start_daemon)
            ok = await _wait_daemon_ready(timeout_s=30)
            if not ok:
                logger.error("Kubo daemon did not become ready in 30s")
        status["daemon"] = await _daemon_is_up()

        # 4. Key
        await _ensure_key_restored(db)
        status["key"] = _key_exists()

        logger.info("ensure_kubo_running done: %s", status)
        return status
    except Exception as e:
        logger.exception("ensure_kubo_running failed: %s", e)
        return {**status, "error": str(e)}


async def export_current_key_to_db(db) -> dict:
    """Export the live IPNS key and store it base64-encoded in MongoDB.

    Must be invoked while the key exists on this host (e.g. from preview).
    """
    import tempfile as _tmp
    with _tmp.NamedTemporaryFile(suffix=".key", delete=False) as f:
        tmp_path = f.name
    try:
        loop = asyncio.get_event_loop()
        p = await loop.run_in_executor(None, lambda: _run_ipfs(
            ["key", "export", IPNS_KEY_NAME, "-o", tmp_path], timeout=30,
        ))
        if p.returncode != 0:
            raise RuntimeError(f"ipfs key export failed: {p.stderr.decode(errors='ignore')}")
        data = Path(tmp_path).read_bytes()
        from datetime import datetime, timezone
        await db.system.update_one(
            {"_id": "ipns_key_backup"},
            {"$set": {
                "key_b64": base64.b64encode(data).decode("ascii"),
                "size": len(data),
                "saved_at": datetime.now(timezone.utc).isoformat(),
            }},
            upsert=True,
        )
        return {"ok": True, "size": len(data)}
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
