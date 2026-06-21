"""FastAPI backend for the IPFS decentralized menu app."""
import os
import logging
import asyncio
import uuid
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, APIRouter, HTTPException, Header
from fastapi.responses import JSONResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field, ConfigDict
from starlette.middleware.cors import CORSMiddleware

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

from telegram_bot import start_bot, stop_bot  # noqa: E402
from ipfs_publisher import publish_catalog, ipns_get_key  # noqa: E402
from ipfs_bootstrap import ensure_kubo_running, export_current_key_to_db  # noqa: E402

ADMIN_IDS = [int(x.strip()) for x in os.environ.get("TELEGRAM_ADMIN_IDS", "").split(",") if x.strip()]
TELEGRAM_HANDLE = os.environ.get("TELEGRAM_PUBLIC_HANDLE", "")
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "")


# ----------- Models -----------
class Category(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    slug: str
    description: Optional[str] = ""
    icon: Optional[str] = "Package"
    image_url: Optional[str] = None
    image_cid: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CategoryCreate(BaseModel):
    name: str
    description: Optional[str] = ""
    icon: Optional[str] = "Package"


class Product(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    category_id: str
    category_name: Optional[str] = ""
    subcategory_id: Optional[str] = None
    subcategory_name: Optional[str] = ""
    description: Optional[str] = ""
    price: float
    unit: str
    variants: Optional[List[dict]] = None  # list of {label, price}
    photo_url: Optional[str] = None
    photo_cid: Optional[str] = None
    video_url: Optional[str] = None
    video_cid: Optional[str] = None
    in_stock: bool = True
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


CATALOG_CATEGORY_PROJECTION = {"_id": 0, "id": 1, "name": 1, "slug": 1, "description": 1, "icon": 1, "image_url": 1, "image_cid": 1, "created_at": 1}
CATALOG_PRODUCT_PROJECTION = {"_id": 0, "id": 1, "name": 1, "category_id": 1, "category_name": 1, "subcategory_id": 1, "subcategory_name": 1, "description": 1, "price": 1, "unit": 1, "variants": 1, "photo_url": 1, "photo_cid": 1, "video_url": 1, "video_cid": 1, "in_stock": 1, "sort_order": 1, "badge": 1, "created_at": 1}
CATALOG_SUBCATEGORY_PROJECTION = {"_id": 0, "id": 1, "name": 1, "category_id": 1, "sort_order": 1, "created_at": 1}


# ----------- Helpers -----------
async def build_catalog() -> dict:
    """Generate the public catalog.json from MongoDB."""
    cats = await db.categories.find({}, CATALOG_CATEGORY_PROJECTION).sort("created_at", 1).to_list(1000)
    subs = await db.subcategories.find({}, CATALOG_SUBCATEGORY_PROJECTION).sort("sort_order", 1).to_list(2000)
    prods = await db.products.find({}, CATALOG_PRODUCT_PROJECTION).sort([("sort_order", 1), ("created_at", -1)]).to_list(5000)
    info_doc = await db.system.find_one({"_id": "site_info"}, {"_id": 0}) or {}
    badge_doc = await db.system.find_one({"_id": "splash_badges"}, {"_id": 0}) or {}
    info = {
        "title": info_doc.get("title", "Info"),
        "description": info_doc.get("description", ""),
        "links": info_doc.get("links", []),
    }
    return {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "telegram": {
            "handle": TELEGRAM_HANDLE,
            "url": f"https://t.me/{TELEGRAM_HANDLE}" if TELEGRAM_HANDLE else "",
        },
        "info": info,
        "badges": badge_doc.get("badges") or [],
        "categories": cats,
        "subcategories": subs,
        "products": prods,
    }


async def publish_catalog_now():
    """Re-build catalog from DB and publish to IPFS+IPNS. Stores last result in DB."""
    try:
        catalog = await build_catalog()
        result = await publish_catalog(catalog)
        await db.system.update_one(
            {"_id": "ipfs_state"},
            {"$set": {**result, "updated_at": datetime.now(timezone.utc).isoformat()}},
            upsert=True,
        )
        logger.info("Catalog published: %s", result)
        return result
    except Exception as e:
        logger.exception("publish_catalog_now failed: %s", e)
        return None


# ----------- Lifespan -----------
@asynccontextmanager
async def lifespan(app: FastAPI):
    count = await db.categories.count_documents({})
    if count == 0:
        defaults = [
            {"name": "Antipasti", "slug": "antipasti", "description": "Selezione di salumi e formaggi", "icon": "UtensilsCrossed"},
            {"name": "Pasta Fresca", "slug": "pasta-fresca", "description": "Pasta artigianale", "icon": "Wheat"},
            {"name": "Dolci", "slug": "dolci", "description": "Dessert tradizionali", "icon": "Cake"},
        ]
        for d in defaults:
            cat = Category(**d)
            doc = cat.model_dump()
            doc["created_at"] = doc["created_at"].isoformat()
            await db.categories.insert_one(doc)
        logger.info("Seeded default categories")

    # Self-heal Kubo / IPNS in the background — never block startup
    asyncio.create_task(ensure_kubo_running(db))

    bot_task = asyncio.create_task(start_bot(db, publish_catalog_now))
    logger.info("Telegram bot task started")

    # First catalog publish (so the IPNS name resolves to something)
    asyncio.create_task(publish_catalog_now())

    yield

    await stop_bot()
    bot_task.cancel()
    try:
        await bot_task
    except asyncio.CancelledError:
        pass
    client.close()


app = FastAPI(lifespan=lifespan)
api_router = APIRouter(prefix="/api")


# ----------- Routes -----------
@api_router.get("/")
async def root():
    return {"message": "IPFS Menu API", "telegram": TELEGRAM_HANDLE}


@api_router.get("/config")
async def get_config():
    state = await db.system.find_one({"_id": "ipfs_state"}, {"_id": 0})
    return {
        "telegram_handle": TELEGRAM_HANDLE,
        "telegram_url": f"https://t.me/{TELEGRAM_HANDLE}" if TELEGRAM_HANDLE else "",
        "ipfs": state or {},
    }


import httpx as _httpx_for_proxy  # noqa: E402

# Production backend URL — used to proxy /catalog.json from preview to production
# so that any frontend bundle with a stale REACT_APP_BACKEND_URL pointing to
# preview always sees the live data. Configurable via env.
PROD_CATALOG_PROXY_URL = os.environ.get(
    "PROD_CATALOG_PROXY_URL",
    "https://telegram-product-hub.emergent.host/api/catalog.json",
)


def _is_preview_host() -> bool:
    mu = os.environ.get("MONGO_URL", "")
    return "localhost" in mu or "127.0.0.1" in mu


@api_router.get("/catalog.json")
async def catalog_fallback():
    """Public read-only fallback for the catalog.

    On preview hosts, proxy to production so any cached frontend bundle that
    still points its REACT_APP_BACKEND_URL to preview keeps showing real data.
    """
    if _is_preview_host():
        try:
            async with _httpx_for_proxy.AsyncClient(timeout=15.0) as client:
                r = await client.get(PROD_CATALOG_PROXY_URL)
                if r.status_code == 200:
                    return JSONResponse(r.json())
        except Exception as e:
            logger.warning("catalog proxy failed: %s — falling back to local DB", e)
    return JSONResponse(await build_catalog())


@api_router.get("/ipfs/state")
async def ipfs_state():
    state = await db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
    if not state.get("ipns_name"):
        state["ipns_name"] = await ipns_get_key()
    return state


@api_router.post("/ipfs/republish")
async def ipfs_republish(x_admin_secret: Optional[str] = Header(None)):
    if not ADMIN_SECRET or x_admin_secret != ADMIN_SECRET:
        raise HTTPException(403, "forbidden")
    return await publish_catalog_now() or {"ok": False}


@api_router.post("/admin/save_ipns_key")
async def save_ipns_key(x_admin_secret: Optional[str] = Header(None)):
    """Export the current IPNS key and store an encrypted backup in MongoDB.
    Run this once from any host where the key already exists (e.g. preview).
    After that, production containers will auto-restore the key on startup.
    """
    if not ADMIN_SECRET or x_admin_secret != ADMIN_SECRET:
        raise HTTPException(403, "forbidden")
    try:
        return await export_current_key_to_db(db)
    except Exception as e:
        raise HTTPException(500, str(e))


@api_router.post("/admin/bootstrap_ipfs")
async def admin_bootstrap_ipfs(x_admin_secret: Optional[str] = Header(None)):
    """Force-run the kubo self-heal procedure now (download + repo init + key restore + daemon)."""
    if not ADMIN_SECRET or x_admin_secret != ADMIN_SECRET:
        raise HTTPException(403, "forbidden")
    return await ensure_kubo_running(db)


# Categories (legacy listing endpoints kept for compatibility / admin)
@api_router.get("/categories", response_model=List[Category])
async def list_categories():
    return await db.categories.find({}, CATALOG_CATEGORY_PROJECTION).sort("created_at", 1).to_list(1000)


@api_router.get("/products", response_model=List[Product])
async def list_products(category_id: Optional[str] = None, search: Optional[str] = None):
    q: dict = {}
    if category_id:
        q["category_id"] = category_id
    if search:
        q["name"] = {"$regex": search, "$options": "i"}
    return await db.products.find(q, CATALOG_PRODUCT_PROJECTION).sort("created_at", -1).to_list(2000)


# ----------- Backup / Restore (admin only via secret header) -----------
@api_router.get("/backup")
async def backup(x_admin_secret: Optional[str] = Header(None)):
    if not ADMIN_SECRET or x_admin_secret != ADMIN_SECRET:
        raise HTTPException(403, "forbidden")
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


class RestorePayload(BaseModel):
    categories: List[dict]
    products: List[dict]


@api_router.post("/restore")
async def restore(payload: RestorePayload, x_admin_secret: Optional[str] = Header(None)):
    if not ADMIN_SECRET or x_admin_secret != ADMIN_SECRET:
        raise HTTPException(403, "forbidden")
    await db.categories.delete_many({})
    await db.products.delete_many({})
    if payload.categories:
        await db.categories.insert_many(payload.categories)
    if payload.products:
        await db.products.insert_many(payload.products)
    result = await publish_catalog_now()
    return {"ok": True, "ipfs": result, "categories": len(payload.categories), "products": len(payload.products)}


app.include_router(api_router)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
