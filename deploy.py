"""
Deploy module: uploads landing page + products.json to IPFS via Pinata,
then updates the ENS contenthash record on-chain.

Environment variables required:
  PINATA_API_KEY        - Pinata JWT or API key
  PINATA_API_SECRET     - Pinata API secret (if not using JWT)
  PINATA_JWT            - Pinata JWT token (preferred over key/secret)
  ENS_DOMAIN            - e.g. mystore.eth
  ETH_RPC_URL           - e.g. https://mainnet.infura.io/v3/YOUR_KEY
  ETH_PRIVATE_KEY       - private key of the ENS controller wallet (hex, no 0x prefix)
  SITE_NAME             - display name for the site
  SITE_DESCRIPTION      - meta description
  HERO_TITLE            - hero section title
  HERO_SUBTITLE         - hero section subtitle (gradient)
  HERO_DESCRIPTION      - hero paragraph
  PRODUCTS_FILE         - path to products.json (default: static/products.json)
  IPFS_GATEWAY          - public gateway base URL (default: https://cloudflare-ipfs.com/ipfs)
"""

import json
import os
import re
import requests
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# ── config ────────────────────────────────────────────────────────────────────

PINATA_JWT = os.environ.get("PINATA_JWT", "")
PINATA_KEY = os.environ.get("PINATA_API_KEY", "")
PINATA_SECRET = os.environ.get("PINATA_API_SECRET", "")
ENS_DOMAIN = os.environ.get("ENS_DOMAIN", "")
ETH_RPC_URL = os.environ.get("ETH_RPC_URL", "")
ETH_PRIVATE_KEY = os.environ.get("ETH_PRIVATE_KEY", "")
IPFS_GATEWAY = os.environ.get("IPFS_GATEWAY", "https://cloudflare-ipfs.com/ipfs")

PRODUCTS_FILE = Path(os.environ.get("PRODUCTS_FILE", "static/products.json"))
STATIC_DIR = Path(os.environ.get("STATIC_DIR", "static"))
TEMPLATE_FILE = STATIC_DIR / "index.html"
STATUS_FILE = Path("status.json")

SITE_NAME = os.environ.get("SITE_NAME", "MyStore")
SITE_DESCRIPTION = os.environ.get("SITE_DESCRIPTION", "Decentralized store on IPFS")
HERO_TITLE = os.environ.get("HERO_TITLE", "Benvenuto su")
HERO_SUBTITLE = os.environ.get("HERO_SUBTITLE", SITE_NAME)
HERO_DESCRIPTION = os.environ.get("HERO_DESCRIPTION", "Il tuo negozio decentralizzato.")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "mystore_bot")
ENS_ETHERSCAN_URL = (
    f"https://app.ens.domains/{ENS_DOMAIN}" if ENS_DOMAIN else "#"
)


# ── Pinata helpers ────────────────────────────────────────────────────────────

def _pinata_headers() -> dict:
    if PINATA_JWT:
        return {"Authorization": f"Bearer {PINATA_JWT}"}
    return {"pinata_api_key": PINATA_KEY, "pinata_secret_api_key": PINATA_SECRET}


def pin_json(data: dict, name: str) -> str:
    """Pin a JSON object to IPFS via Pinata; returns CID."""
    url = "https://api.pinata.cloud/pinning/pinJSONToIPFS"
    payload = {
        "pinataContent": data,
        "pinataMetadata": {"name": name},
        "pinataOptions": {"cidVersion": 1},
    }
    resp = requests.post(url, json=payload, headers=_pinata_headers(), timeout=30)
    resp.raise_for_status()
    return resp.json()["IpfsHash"]


def pin_file(content: bytes, filename: str, mime: str = "text/html") -> str:
    """Pin a single file to IPFS via Pinata; returns CID."""
    url = "https://api.pinata.cloud/pinning/pinFileToIPFS"
    files = {"file": (filename, content, mime)}
    metadata = json.dumps({"name": filename})
    data = {
        "pinataMetadata": metadata,
        "pinataOptions": json.dumps({"cidVersion": 1}),
    }
    resp = requests.post(url, files=files, data=data,
                         headers=_pinata_headers(), timeout=60)
    resp.raise_for_status()
    return resp.json()["IpfsHash"]


# ── HTML templating ───────────────────────────────────────────────────────────

def render_html(products_cid: str, page_cid: str = "PENDING") -> str:
    template = TEMPLATE_FILE.read_text()
    products_gateway = f"{IPFS_GATEWAY}/{products_cid}"
    replacements = {
        "{{SITE_NAME}}": SITE_NAME,
        "{{SITE_DESCRIPTION}}": SITE_DESCRIPTION,
        "{{ENS_DOMAIN}}": ENS_DOMAIN or "mystore.eth",
        "{{HERO_TITLE}}": HERO_TITLE,
        "{{HERO_SUBTITLE}}": HERO_SUBTITLE,
        "{{HERO_DESCRIPTION}}": HERO_DESCRIPTION,
        "{{BOT_USERNAME}}": BOT_USERNAME,
        "{{ENS_ETHERSCAN_URL}}": ENS_ETHERSCAN_URL,
        "{{PAGE_CID}}": page_cid,
        "{{PRODUCTS_CID}}": products_cid,
        "{{PRODUCTS_GATEWAY_URL}}": products_gateway,
        "{{YEAR}}": str(datetime.now().year),
    }
    html = template
    for k, v in replacements.items():
        html = html.replace(k, v)
    return html


# ── ENS update ────────────────────────────────────────────────────────────────

def update_ens_contenthash(cid: str) -> str:
    """
    Update ENS contenthash to point to the new IPFS CID.
    Returns a status string.
    Requires web3, eth-ens-namehash packages.
    """
    if not ENS_DOMAIN or not ETH_RPC_URL or not ETH_PRIVATE_KEY:
        return "ENS non configurato (variabili mancanti)"

    try:
        from web3 import Web3
        from ens import ENS
    except ImportError:
        return "web3/ens non installato — esegui: pip install web3 eth-ens-namehash"

    try:
        w3 = Web3(Web3.HTTPProvider(ETH_RPC_URL))
        if not w3.is_connected():
            return "Impossibile connettersi al nodo ETH"

        ns = ENS.from_web3(w3)
        account = w3.eth.account.from_key(ETH_PRIVATE_KEY)
        w3.eth.default_account = account.address

        # Encode CID as ipfs contenthash (0xe3010170 prefix for CIDv1 dag-pb)
        # For CIDv1 base32 we encode as: 0xe3 0x01 0x01 0x70 + multihash
        # Simpler: use eth_ens_namehash to encode
        contenthash = _encode_ipfs_contenthash(cid)

        resolver_addr = ns.resolver(ENS_DOMAIN)
        if not resolver_addr:
            return f"Nessun resolver trovato per {ENS_DOMAIN}"

        abi = [{"inputs":[{"type":"bytes32"},{"type":"bytes"}],
                "name":"setContenthash","outputs":[],"stateMutability":"nonpayable","type":"function"}]
        resolver = w3.eth.contract(address=resolver_addr, abi=abi)
        name_hash = ns.namehash(ENS_DOMAIN)

        tx = resolver.functions.setContenthash(name_hash, contenthash).build_transaction({
            "from": account.address,
            "nonce": w3.eth.get_transaction_count(account.address),
            "gas": 100000,
            "gasPrice": w3.eth.gas_price,
        })
        signed = account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.rawTransaction)
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        return f"✅ TX: {tx_hash.hex()} (block {receipt.blockNumber})"

    except Exception as e:
        return f"❌ Errore ENS: {e}"


def _encode_ipfs_contenthash(cid: str) -> bytes:
    """Encode a CIDv1 as ENS contenthash bytes."""
    import base64
    # contenthash encoding: 0xe3 0x01 (ipfs namespace) + CID bytes
    # CIDv1 base32 → decode to bytes
    try:
        import base58
        # CIDv0 (Qm...)
        if cid.startswith("Qm"):
            cid_bytes = base58.b58decode(cid)
            return b"\xe3\x01" + cid_bytes
    except ImportError:
        pass
    # CIDv1 base32 (bafy...)
    # strip the multibase prefix 'b' and decode base32
    try:
        raw = cid.lstrip("b")
        pad = (8 - len(raw) % 8) % 8
        cid_bytes = base64.b32decode(raw.upper() + "=" * pad)
        return b"\xe3\x01" + cid_bytes
    except Exception:
        return b"\xe3\x01" + cid.encode()


# ── main Deployer ─────────────────────────────────────────────────────────────

class Deployer:
    def deploy(self) -> dict:
        print("[deploy] Caricamento prodotti…")
        products_data = json.loads(PRODUCTS_FILE.read_text())

        print("[deploy] Pin products.json su IPFS…")
        products_cid = pin_json(products_data, "products.json")
        print(f"[deploy] products_cid = {products_cid}")

        print("[deploy] Rendering HTML…")
        html = render_html(products_cid)

        print("[deploy] Pin index.html su IPFS…")
        page_cid = pin_file(html.encode(), "index.html", "text/html")
        print(f"[deploy] page_cid = {page_cid}")

        print("[deploy] Aggiornamento ENS…")
        ens_status = update_ens_contenthash(page_cid)
        print(f"[deploy] ENS: {ens_status}")

        gateway_url = f"{IPFS_GATEWAY}/{page_cid}"
        status = {
            "page_cid": page_cid,
            "products_cid": products_cid,
            "ens_domain": ENS_DOMAIN,
            "ens_status": ens_status,
            "gateway_url": gateway_url,
            "deployed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        STATUS_FILE.write_text(json.dumps(status, indent=2))
        return {**status, "gateway_url": gateway_url}


if __name__ == "__main__":
    d = Deployer()
    result = d.deploy()
    print("\n=== Deploy completato ===")
    for k, v in result.items():
        print(f"  {k}: {v}")
