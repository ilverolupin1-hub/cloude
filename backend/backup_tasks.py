"""Background tasks: daily auto-backup pinned to IPFS, IPNS key export/import."""
import os
import json
import asyncio
import logging
import subprocess
from datetime import datetime, timezone
from io import BytesIO

import httpx

logger = logging.getLogger(__name__)

PINATA_JWT = os.environ.get("PINATA_JWT", "")
PINATA_API_URL = "https://api.pinata.cloud/pinning/pinFileToIPFS"
PINATA_UNPIN_URL = "https://api.pinata.cloud/pinning/unpin/{cid}"
PINATA_LIST_URL = "https://api.pinata.cloud/data/pinList"

IPFS_BIN = os.environ.get("IPFS_BIN", "/app/bin/ipfs")
IPFS_PATH = os.environ.get("IPFS_PATH", "/app/.ipfs")
IPNS_KEY_NAME = os.environ.get("IPNS_KEY_NAME", "self")

BACKUP_KEEP_DAYS = 14


async def make_backup_payload(db) -> dict:
    cats = await db.categories.find({}, {"_id": 0}).to_list(10000)
    prods = await db.products.find({}, {"_id": 0}).to_list(10000)
    state = await db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
    return {
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "ipfs_state": state,
        "categories": cats,
        "products": prods,
    }


async def pin_backup_to_ipfs(payload: dict) -> dict:
    """Pin the backup JSON to Pinata. Returns {cid, name, size}."""
    if not PINATA_JWT:
        raise RuntimeError("PINATA_JWT not configured")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    name = f"ilveropinko-backup-{today}"
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    headers = {"Authorization": f"Bearer {PINATA_JWT}"}
    files = {"file": (f"{name}.json", body, "application/json")}
    # Pinata metadata for later listing/cleanup
    data = {
        "pinataMetadata": json.dumps({
            "name": name,
            "keyvalues": {"type": "auto-backup", "date": today},
        }),
        "pinataOptions": json.dumps({"cidVersion": 1}),
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(PINATA_API_URL, headers=headers, files=files, data=data)
        r.raise_for_status()
        out = r.json()
    return {"cid": out["IpfsHash"], "name": name, "size": out.get("PinSize", len(body))}


async def list_old_backups() -> list:
    """List previous auto-backups on Pinata (returns list of {ipfs_pin_hash, date_pinned})."""
    if not PINATA_JWT:
        return []
    headers = {"Authorization": f"Bearer {PINATA_JWT}"}
    params = {
        "status": "pinned",
        "metadata[keyvalues]": json.dumps({"type": {"value": "auto-backup", "op": "eq"}}),
        "pageLimit": 100,
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.get(PINATA_LIST_URL, headers=headers, params=params)
        if r.status_code != 200:
            logger.warning("Pinata list failed: %s %s", r.status_code, r.text[:200])
            return []
        return r.json().get("rows", [])


async def unpin_old_backups(keep: int = BACKUP_KEEP_DAYS):
    """Keep only the N most recent auto-backups; unpin the rest."""
    items = await list_old_backups()
    items.sort(key=lambda x: x.get("date_pinned", ""), reverse=True)
    to_remove = items[keep:]
    if not to_remove:
        return 0
    headers = {"Authorization": f"Bearer {PINATA_JWT}"}
    removed = 0
    async with httpx.AsyncClient(timeout=30.0) as client:
        for it in to_remove:
            cid = it.get("ipfs_pin_hash")
            if not cid:
                continue
            try:
                r = await client.delete(PINATA_UNPIN_URL.format(cid=cid), headers=headers)
                if r.status_code in (200, 202):
                    removed += 1
            except Exception as e:
                logger.warning("Unpin %s failed: %s", cid, e)
    logger.info("Unpinned %d old auto-backups", removed)
    return removed


async def run_daily_backup(db, application, admin_ids: list) -> dict:
    """Generate backup, pin to IPFS, notify admins. Returns result dict."""
    from telegram.constants import ParseMode

    logger.info("Running daily auto-backup...")
    payload = await make_backup_payload(db)
    try:
        result = await pin_backup_to_ipfs(payload)
    except Exception as e:
        logger.exception("auto-backup pin failed")
        for aid in admin_ids:
            try:
                await application.bot.send_message(
                    chat_id=aid,
                    text=f"⚠️ Auto-backup fallito: {e}",
                )
            except Exception:
                pass
        return {"ok": False, "error": str(e)}

    # Store in DB history
    record = {
        "type": "auto-backup",
        "cid": result["cid"],
        "name": result["name"],
        "size": result["size"],
        "categories": len(payload["categories"]),
        "products": len(payload["products"]),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.backup_history.insert_one(record.copy())

    # Cleanup old
    try:
        await unpin_old_backups(BACKUP_KEEP_DAYS)
    except Exception as e:
        logger.warning("cleanup failed: %s", e)

    # Notify admins with CID and instructions
    msg = (
        f"💾 *Backup automatico completato*\n\n"
        f"📅 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"📦 {record['categories']} categorie · {record['products']} prodotti\n\n"
        f"🔐 *CID Backup IPFS:*\n`{result['cid']}`\n\n"
        f"🌐 Download:\nhttps://ipfs.io/ipfs/{result['cid']}\n\n"
        f"💡 *Per ripristinare:* scarica il JSON dal link sopra, "
        f"reinvialo al bot con didascalia */restore*."
    )
    for aid in admin_ids:
        try:
            await application.bot.send_message(chat_id=aid, text=msg, parse_mode=ParseMode.MARKDOWN)
        except Exception as e:
            logger.warning("notify admin %s failed: %s", aid, e)

    return {"ok": True, **record}


# ---------------- IPNS key export / import ----------------
def _run_ipfs(args: list) -> subprocess.CompletedProcess:
    env = {**os.environ, "IPFS_PATH": IPFS_PATH}
    return subprocess.run([IPFS_BIN, *args], capture_output=True, env=env, timeout=30)


async def export_ipns_key() -> bytes:
    """Export the IPNS key as a binary blob. Caller MUST keep it secret."""
    # Use a temp file path because `ipfs key export` writes to a file
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".key", delete=False) as f:
        tmp_path = f.name
    try:
        loop = asyncio.get_event_loop()
        p = await loop.run_in_executor(None, lambda: subprocess.run(
            [IPFS_BIN, "key", "export", IPNS_KEY_NAME, "-o", tmp_path],
            capture_output=True, env={**os.environ, "IPFS_PATH": IPFS_PATH}, timeout=30,
        ))
        if p.returncode != 0:
            raise RuntimeError(f"ipfs key export failed: {p.stderr.decode()}")
        with open(tmp_path, "rb") as f:
            data = f.read()
        return data
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass


async def import_ipns_key(key_bytes: bytes, replace: bool = True) -> str:
    """Import a previously-exported IPNS key. Returns the new IPNS name (k51...)."""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".key", delete=False) as f:
        f.write(key_bytes)
        tmp_path = f.name
    try:
        loop = asyncio.get_event_loop()
        if replace:
            # Remove existing key with same name (best-effort)
            await loop.run_in_executor(None, lambda: subprocess.run(
                [IPFS_BIN, "key", "rm", IPNS_KEY_NAME],
                capture_output=True, env={**os.environ, "IPFS_PATH": IPFS_PATH}, timeout=30,
            ))
        p = await loop.run_in_executor(None, lambda: subprocess.run(
            [IPFS_BIN, "key", "import", IPNS_KEY_NAME, tmp_path],
            capture_output=True, env={**os.environ, "IPFS_PATH": IPFS_PATH}, timeout=30,
        ))
        if p.returncode != 0:
            raise RuntimeError(f"ipfs key import failed: {p.stderr.decode()}")
        return p.stdout.decode().strip()
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
