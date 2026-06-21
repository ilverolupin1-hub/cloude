"""IPFS publishing helpers.

Publishes catalog.json to IPFS (pinned on Pinata) and updates the local
IPNS name so that ENS contenthash never needs to change.
"""
import os
import json
import logging
import asyncio
import httpx

logger = logging.getLogger(__name__)

PINATA_JWT = os.environ.get("PINATA_JWT", "")
PINATA_API_URL = "https://api.pinata.cloud/pinning/pinFileToIPFS"
IPFS_API = os.environ.get("IPFS_API", "http://127.0.0.1:5001")
IPNS_KEY_NAME = os.environ.get("IPNS_KEY_NAME", "self")


async def _ipfs_post(path: str, files=None, params=None):
    async with httpx.AsyncClient(timeout=90.0) as client:
        r = await client.post(f"{IPFS_API}/api/v0/{path}", params=params, files=files)
        r.raise_for_status()
        return r


async def pin_json_pinata(name: str, data: dict) -> dict:
    """Pin a JSON document to Pinata with CIDv1. Returns {cid, url}."""
    if not PINATA_JWT:
        raise RuntimeError("PINATA_JWT not configured")
    headers = {"Authorization": f"Bearer {PINATA_JWT}"}
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    files = {"file": (f"{name}.json", payload, "application/json")}
    data_form = {"pinataOptions": json.dumps({"cidVersion": 1})}
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(PINATA_API_URL, headers=headers, files=files, data=data_form)
        r.raise_for_status()
        out = r.json()
    cid = out["IpfsHash"]
    return {"cid": cid, "url": f"https://gateway.pinata.cloud/ipfs/{cid}"}


async def ipfs_add_json(data: dict) -> str:
    """Add JSON to the local kubo node (no pinning); returns CID."""
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    files = {"file": ("catalog.json", payload, "application/json")}
    r = await _ipfs_post("add", files=files, params={"pin": "true", "cid-version": "1"})
    line = r.text.strip().split("\n")[-1]
    return json.loads(line)["Hash"]


async def ipns_publish(cid: str) -> str:
    """Publish the given CID to our IPNS name. Returns the IPNS name."""
    r = await _ipfs_post(
        "name/publish",
        params={
            "arg": f"/ipfs/{cid}",
            "key": IPNS_KEY_NAME,
            "lifetime": "168h",
            "ttl": "1m",
        },
    )
    return r.json().get("Name", "")


async def ipns_get_key() -> str:
    """Return the public IPNS name (k51...)."""
    r = await _ipfs_post("key/list", params={"l": "true"})
    for k in r.json().get("Keys", []):
        if k.get("Name") == IPNS_KEY_NAME:
            return k.get("Id", "")
    return ""


async def publish_catalog(catalog: dict) -> dict:
    """Pin catalog.json to Pinata, then publish IPNS pointing to the Pinata CID.

    Strategy:
    1. Pin to Pinata (always reachable via public gateways immediately)
    2. Use the Pinata CID as the canonical one for IPNS (so anyone resolving
       the IPNS will fetch the catalog from Pinata, not from our local kubo
       which sits behind NAT and is not reachable from the public network).
    3. Also add to local kubo as a best-effort cache.
    """
    # Pin to Pinata first — this is the CID that must end up in IPNS
    try:
        pinata = await pin_json_pinata("catalog", catalog)
        cid = pinata["cid"]
        logger.info("Catalog pinned to Pinata: %s", cid)
    except Exception as e:
        logger.exception("Pinata pin failed: %s", e)
        cid = None

    # Fallback: if Pinata is down, try the local node
    if not cid:
        try:
            cid = await ipfs_add_json(catalog)
            logger.warning("Pinata unreachable — using LOCAL kubo CID: %s "
                           "(may not be reachable from public gateways)", cid)
        except Exception as e:
            logger.warning("Local IPFS add also failed: %s", e)

    if not cid:
        raise RuntimeError("Could not publish catalog to IPFS (Pinata+local both failed)")

    # Best-effort: also add the same JSON locally so kubo can serve it
    try:
        local_cid = await ipfs_add_json(catalog)
        if local_cid != cid:
            logger.info("Local kubo cached as %s (canonical IPNS uses Pinata CID %s)",
                        local_cid, cid)
    except Exception as e:
        logger.warning("Local IPFS cache add failed (non-fatal): %s", e)

    # Publish IPNS pointing to the CANONICAL (Pinata) CID
    ipns_name = ""
    try:
        ipns_name = await asyncio.wait_for(ipns_publish(cid), timeout=90)
        logger.info("IPNS published: %s -> %s", ipns_name, cid)
    except Exception as e:
        logger.warning("IPNS publish failed (catalog still on IPFS via CID %s): %s", cid, e)

    # Resolve IPNS public key
    try:
        key = await ipns_get_key()
    except Exception as e:
        logger.warning("ipns_get_key failed: %s", e)
        key = ""

    return {
        "cid": cid,
        "ipns_name": key,
        "gateway_url": f"https://ipfs.io/ipfs/{cid}",
        "ipns_url": f"https://ipfs.io/ipns/{key}" if key else None,
    }
