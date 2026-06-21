"""Backend API tests for the IPFS-decentralized menu app (iteration 2).

Covers:
- /api/catalog.json, /api/ipfs/state, /api/config
- Legacy /api/categories and /api/products
- Admin-secured /api/ipfs/republish, /api/backup, /api/restore
- Confirmation that /api/orders no longer exists
"""
import os
import uuid
import requests
import pytest

BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "")
EXPECTED_IPNS = os.environ.get("EXPECTED_IPNS", "")

API = f"{BASE_URL}/api"


# ---------- helpers ----------
@pytest.fixture(scope="module")
def s():
    sess = requests.Session()
    sess.headers.update({"Content-Type": "application/json"})
    return sess


# ---------- catalog ----------
class TestCatalog:
    def test_catalog_json_structure(self, s):
        r = s.get(f"{API}/catalog.json", timeout=30)
        assert r.status_code == 200
        data = r.json()
        for k in ("version", "generated_at", "categories", "products", "telegram"):
            assert k in data, f"missing key {k}"
        assert isinstance(data["categories"], list)
        assert isinstance(data["products"], list)
        assert isinstance(data["telegram"], dict)
        assert data["telegram"].get("handle") == "ilveropinko"
        assert data["telegram"].get("url") == "https://t.me/ilveropinko"
        # No mongodb _id leakage
        for c in data["categories"]:
            assert "_id" not in c
        for p in data["products"]:
            assert "_id" not in p


# ---------- ipfs ----------
class TestIPFSState:
    def test_ipfs_state(self, s):
        r = s.get(f"{API}/ipfs/state", timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ipns_name") == EXPECTED_IPNS
        assert isinstance(d.get("cid"), str) and len(d["cid"]) > 5
        assert d.get("gateway_url", "").startswith("https://")
        assert d.get("ipns_url", "").startswith("https://")
        assert "updated_at" in d


# ---------- config ----------
class TestConfig:
    def test_config_contains_telegram_and_ipfs(self, s):
        r = s.get(f"{API}/config", timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d.get("telegram_handle") == "ilveropinko"
        assert d.get("telegram_url") == "https://t.me/ilveropinko"
        assert isinstance(d.get("ipfs"), dict)
        assert d["ipfs"].get("ipns_name") == EXPECTED_IPNS


# ---------- legacy ----------
class TestLegacyLists:
    def test_categories(self, s):
        r = s.get(f"{API}/categories", timeout=30)
        assert r.status_code == 200
        items = r.json()
        assert isinstance(items, list)
        for c in items:
            assert "_id" not in c
            assert "id" in c and "name" in c and "slug" in c

    def test_products(self, s):
        r = s.get(f"{API}/products", timeout=30)
        assert r.status_code == 200
        items = r.json()
        assert isinstance(items, list)
        for p in items:
            assert "_id" not in p


# ---------- removed orders ----------
class TestOrdersRemoved:
    def test_post_orders_not_found(self, s):
        r = s.post(f"{API}/orders", json={"items": []}, timeout=15)
        assert r.status_code in (404, 405), (
            f"POST /api/orders should be removed (got {r.status_code})"
        )

    def test_get_orders_not_found(self, s):
        r = s.get(f"{API}/orders", timeout=15)
        assert r.status_code in (404, 405)


# ---------- admin auth ----------
class TestAdminAuth:
    def test_republish_without_secret(self, s):
        r = requests.post(f"{API}/ipfs/republish", timeout=15)
        assert r.status_code == 403

    def test_republish_wrong_secret(self, s):
        r = requests.post(
            f"{API}/ipfs/republish",
            headers={"X-Admin-Secret": "wrong"},
            timeout=15,
        )
        assert r.status_code == 403

    def test_backup_without_secret(self, s):
        r = requests.get(f"{API}/backup", timeout=15)
        assert r.status_code == 403

    def test_restore_without_secret(self, s):
        r = requests.post(f"{API}/restore", json={"categories": [], "products": []}, timeout=15)
        assert r.status_code == 403


# ---------- admin functional ----------
class TestAdminFlows:
    def test_republish_with_secret(self, s):
        r = requests.post(
            f"{API}/ipfs/republish",
            headers={"X-Admin-Secret": ADMIN_SECRET},
            timeout=120,
        )
        assert r.status_code == 200, r.text
        d = r.json()
        # Pinata pin should always succeed; cid must be present
        assert isinstance(d, dict)
        assert d.get("cid"), f"republish returned no cid: {d}"
        # ipns_name may be empty if local kubo daemon is down, but key should usually be present
        assert "ipns_name" in d

    def test_backup_with_secret(self, s):
        r = requests.get(
            f"{API}/backup",
            headers={"X-Admin-Secret": ADMIN_SECRET},
            timeout=30,
        )
        assert r.status_code == 200
        d = r.json()
        for k in ("version", "exported_at", "ipfs_state", "categories", "products"):
            assert k in d
        assert isinstance(d["categories"], list)
        assert isinstance(d["products"], list)

    def test_restore_roundtrip(self, s):
        # 1) snapshot current state
        bk = requests.get(
            f"{API}/backup",
            headers={"X-Admin-Secret": ADMIN_SECRET},
            timeout=30,
        ).json()
        original_cats = bk["categories"]
        original_prods = bk["products"]
        assert isinstance(original_cats, list)

        # 2) restore with one extra TEST_ category
        test_cat = {
            "id": str(uuid.uuid4()),
            "name": "TEST_RestoreCat",
            "slug": "test-restorecat",
            "description": "temp",
            "icon": "Package",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        payload = {"categories": original_cats + [test_cat], "products": original_prods}
        r = requests.post(
            f"{API}/restore",
            headers={"X-Admin-Secret": ADMIN_SECRET, "Content-Type": "application/json"},
            json=payload,
            timeout=120,
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("ok") == True  # noqa: E712
        assert d.get("categories") == len(original_cats) + 1
        assert d.get("products") == len(original_prods)
        assert isinstance(d.get("ipfs"), (dict, type(None)))

        # 3) Verify via GET that the test cat exists
        cats = requests.get(f"{API}/categories", timeout=15).json()
        names = [c["name"] for c in cats]
        assert "TEST_RestoreCat" in names

        # 4) Restore back to original (cleanup)
        r2 = requests.post(
            f"{API}/restore",
            headers={"X-Admin-Secret": ADMIN_SECRET, "Content-Type": "application/json"},
            json={"categories": original_cats, "products": original_prods},
            timeout=120,
        )
        assert r2.status_code == 200
        cats2 = requests.get(f"{API}/categories", timeout=15).json()
        names2 = [c["name"] for c in cats2]
        assert "TEST_RestoreCat" not in names2
        # Ensure default seeds still there
        for default in ("Antipasti", "Pasta Fresca", "Dolci"):
            assert default in names2, f"default {default} missing after restore"
