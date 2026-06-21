"""Pinata IPFS upload helper."""
import os
import httpx
import logging

logger = logging.getLogger(__name__)

PINATA_JWT = os.environ.get("PINATA_JWT", "")
PINATA_GATEWAY = os.environ.get("PINATA_GATEWAY", "https://gateway.pinata.cloud").rstrip("/")
PINATA_API_URL = "https://api.pinata.cloud/pinning/pinFileToIPFS"


async def upload_to_ipfs(file_bytes: bytes, filename: str, content_type: str = "application/octet-stream") -> dict:
    """Upload a file to Pinata IPFS. Returns {cid, url}.

    Always uses CIDv1 (base32 lowercase) so the CID can be used as a subdomain
    on public IPFS gateways (e.g. https://<cid>.ipfs.dweb.link).
    Includes 2 retries with exponential backoff for transient network failures.
    """
    if not PINATA_JWT:
        raise RuntimeError("PINATA_JWT not configured")

    import json
    import asyncio
    headers = {"Authorization": f"Bearer {PINATA_JWT}"}
    files = {"file": (filename, file_bytes, content_type)}
    data = {"pinataOptions": json.dumps({"cidVersion": 1})}

    last_err: Exception | None = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=15.0)) as client:
                resp = await client.post(PINATA_API_URL, headers=headers, files=files, data=data)
                resp.raise_for_status()
                out = resp.json()
            cid = out.get("IpfsHash")
            if not cid:
                raise RuntimeError(f"Pinata response missing IpfsHash: {out}")
            url = f"{PINATA_GATEWAY}/ipfs/{cid}"
            logger.info("Uploaded %s to IPFS: %s (attempt %d)", filename, cid, attempt + 1)
            return {"cid": cid, "url": url, "size": out.get("PinSize")}
        except Exception as e:
            last_err = e
            if attempt < 2:
                wait = 2 ** attempt
                logger.warning("Pinata upload attempt %d failed (%s) — retrying in %ds", attempt + 1, e, wait)
                await asyncio.sleep(wait)
    raise RuntimeError(f"Pinata upload failed after 3 attempts: {last_err}")
