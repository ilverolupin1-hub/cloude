"""
Telegram bot for managing a decentralized landing page on IPFS + ENS.

Commands:
  /start       - Welcome message
  /list        - List all products
  /add         - Add a product (interactive wizard)
  /edit <id>   - Edit a product
  /remove <id> - Remove a product
  /deploy      - Deploy current products to IPFS and update ENS
  /status      - Show current IPFS CIDs and ENS record
  /help        - Show help
"""

import asyncio
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

from deploy import Deployer

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ADMIN_IDS = [int(x) for x in os.environ.get("ADMIN_TELEGRAM_IDS", "").split(",") if x.strip()]
PRODUCTS_FILE = Path(os.environ.get("PRODUCTS_FILE", "static/products.json"))

# Conversation states for /add wizard
(ADD_NAME, ADD_DESC, ADD_PRICE, ADD_CURRENCY, ADD_CATEGORY, ADD_EMOJI, ADD_IMAGE, ADD_URL, ADD_CONFIRM) = range(9)
# Conversation states for /edit wizard
(EDIT_SELECT, EDIT_FIELD, EDIT_VALUE) = range(9, 12)


# ── helpers ──────────────────────────────────────────────────────────────────

def is_admin(update: Update) -> bool:
    uid = update.effective_user.id
    if not ADMIN_IDS:
        return True  # open mode when no admins configured
    return uid in ADMIN_IDS


def load_products() -> dict:
    if PRODUCTS_FILE.exists():
        return json.loads(PRODUCTS_FILE.read_text())
    return {"version": 1, "last_updated": now_iso(), "products": []}


def save_products(data: dict):
    data["last_updated"] = now_iso()
    PRODUCTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def product_summary(p: dict) -> str:
    emoji = p.get("emoji", "📦")
    active = "✅" if p.get("active", True) else "❌"
    price = f"{p.get('price', 0)} {p.get('currency', 'EUR')}"
    return f"{active} {emoji} *{escape_md(p['name'])}*\n`{p['id']}` — {escape_md(price)}"


def escape_md(text: str) -> str:
    return re.sub(r"([_*\[\]()~`>#+\-=|{}.!\\])", r"\\\1", str(text))


# ── /start /help ──────────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 *Landing Page Bot*\n\n"
        "Gestisci la tua landing page decentralizzata su IPFS \\+ ENS\\.\n\n"
        "/list — elenca prodotti\n"
        "/add — aggiungi prodotto\n"
        "/edit \\<id\\> — modifica prodotto\n"
        "/remove \\<id\\> — rimuovi prodotto\n"
        "/deploy — pubblica su IPFS e aggiorna ENS\n"
        "/status — stato attuale\n"
        "/help — aiuto",
        parse_mode="MarkdownV2",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, ctx)


# ── /list ─────────────────────────────────────────────────────────────────────

async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    data = load_products()
    products = data.get("products", [])
    if not products:
        await update.message.reply_text("Nessun prodotto. Usa /add per aggiungerne uno.")
        return
    lines = ["📦 *Prodotti attuali:*\n"]
    for p in products:
        lines.append(product_summary(p))
    await update.message.reply_text("\n\n".join(lines), parse_mode="MarkdownV2")


# ── /add wizard ───────────────────────────────────────────────────────────────

async def cmd_add(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("❌ Non sei autorizzato.")
        return ConversationHandler.END
    ctx.user_data["new_product"] = {"id": f"prod_{uuid.uuid4().hex[:8]}"}
    await update.message.reply_text("🛍️ Nuovo prodotto\n\n*Nome del prodotto:*", parse_mode="MarkdownV2")
    return ADD_NAME


async def add_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["new_product"]["name"] = update.message.text.strip()
    await update.message.reply_text("📝 *Descrizione* \\(o /skip\\):", parse_mode="MarkdownV2")
    return ADD_DESC


async def add_desc(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    ctx.user_data["new_product"]["description"] = "" if text == "/skip" else text
    await update.message.reply_text("💶 *Prezzo* \\(es\\. 9\\.99\\):", parse_mode="MarkdownV2")
    return ADD_PRICE


async def add_price(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        price = float(update.message.text.strip().replace(",", "."))
    except ValueError:
        await update.message.reply_text("❌ Prezzo non valido. Riprova:")
        return ADD_PRICE
    ctx.user_data["new_product"]["price"] = round(price, 2)
    keyboard = [[
        InlineKeyboardButton("EUR", callback_data="cur_EUR"),
        InlineKeyboardButton("USD", callback_data="cur_USD"),
        InlineKeyboardButton("ETH", callback_data="cur_ETH"),
        InlineKeyboardButton("USDC", callback_data="cur_USDC"),
    ]]
    await update.message.reply_text("💱 *Valuta:*", parse_mode="MarkdownV2",
                                    reply_markup=InlineKeyboardMarkup(keyboard))
    return ADD_CURRENCY


async def add_currency_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    ctx.user_data["new_product"]["currency"] = query.data.replace("cur_", "")
    await query.edit_message_text("🏷️ *Categoria* \\(o /skip\\):", parse_mode="MarkdownV2")
    return ADD_CATEGORY


async def add_category(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    ctx.user_data["new_product"]["category"] = "" if text == "/skip" else text
    await update.message.reply_text("😀 *Emoji* \\(es\\. 🚀, o /skip\\):", parse_mode="MarkdownV2")
    return ADD_EMOJI


async def add_emoji(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    ctx.user_data["new_product"]["emoji"] = "" if text == "/skip" else text
    await update.message.reply_text("🖼️ *URL immagine* \\(o /skip\\):", parse_mode="MarkdownV2")
    return ADD_IMAGE


async def add_image(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    ctx.user_data["new_product"]["image"] = "" if text == "/skip" else text
    await update.message.reply_text("🔗 *URL acquisto* \\(o /skip\\):", parse_mode="MarkdownV2")
    return ADD_URL


async def add_url(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    ctx.user_data["new_product"]["url"] = "" if text == "/skip" else text
    ctx.user_data["new_product"]["active"] = True
    p = ctx.user_data["new_product"]
    preview = (
        f"✅ *Riepilogo prodotto:*\n\n"
        f"*Nome:* {escape_md(p['name'])}\n"
        f"*Desc:* {escape_md(p.get('description', '—'))}\n"
        f"*Prezzo:* {escape_md(str(p['price']))} {escape_md(p.get('currency','EUR'))}\n"
        f"*Categoria:* {escape_md(p.get('category', '—'))}\n"
        f"*ID:* `{p['id']}`\n\n"
        "Confermi?"
    )
    keyboard = [[
        InlineKeyboardButton("✅ Sì, aggiungi", callback_data="add_confirm"),
        InlineKeyboardButton("❌ Annulla", callback_data="add_cancel"),
    ]]
    await update.message.reply_text(preview, parse_mode="MarkdownV2",
                                    reply_markup=InlineKeyboardMarkup(keyboard))
    return ADD_CONFIRM


async def add_confirm_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "add_confirm":
        data = load_products()
        data["products"].append(ctx.user_data.pop("new_product"))
        save_products(data)
        await query.edit_message_text(
            "✅ Prodotto aggiunto\\! Usa /deploy per pubblicare le modifiche\\.",
            parse_mode="MarkdownV2"
        )
    else:
        ctx.user_data.pop("new_product", None)
        await query.edit_message_text("❌ Operazione annullata\\.", parse_mode="MarkdownV2")
    return ConversationHandler.END


async def add_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("new_product", None)
    await update.message.reply_text("❌ Operazione annullata.")
    return ConversationHandler.END


# ── /remove ───────────────────────────────────────────────────────────────────

async def cmd_remove(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("❌ Non sei autorizzato.")
        return
    args = ctx.args
    if not args:
        await update.message.reply_text("Uso: /remove <id_prodotto>")
        return
    pid = args[0]
    data = load_products()
    before = len(data["products"])
    data["products"] = [p for p in data["products"] if p["id"] != pid]
    if len(data["products"]) == before:
        await update.message.reply_text(f"❌ Prodotto `{pid}` non trovato.", parse_mode="MarkdownV2")
        return
    save_products(data)
    await update.message.reply_text(
        f"🗑️ Prodotto `{escape_md(pid)}` rimosso\\. Usa /deploy per pubblicare\\.",
        parse_mode="MarkdownV2"
    )


# ── /edit wizard ──────────────────────────────────────────────────────────────

EDITABLE_FIELDS = ["name", "description", "price", "currency", "category", "emoji", "image", "url", "active"]


async def cmd_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("❌ Non sei autorizzato.")
        return ConversationHandler.END
    args = ctx.args
    if not args:
        await update.message.reply_text("Uso: /edit <id_prodotto>")
        return ConversationHandler.END
    pid = args[0]
    data = load_products()
    product = next((p for p in data["products"] if p["id"] == pid), None)
    if not product:
        await update.message.reply_text(f"❌ Prodotto `{pid}` non trovato.", parse_mode="MarkdownV2")
        return ConversationHandler.END
    ctx.user_data["edit_pid"] = pid
    keyboard = [[InlineKeyboardButton(f.capitalize(), callback_data=f"ef_{f}")] for f in EDITABLE_FIELDS]
    keyboard.append([InlineKeyboardButton("❌ Annulla", callback_data="ef_cancel")])
    await update.message.reply_text(
        f"✏️ Editing `{escape_md(pid)}`\nQuale campo vuoi modificare?",
        parse_mode="MarkdownV2",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return EDIT_FIELD


async def edit_field_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    field = query.data.replace("ef_", "")
    if field == "cancel":
        ctx.user_data.pop("edit_pid", None)
        await query.edit_message_text("❌ Modifica annullata\\.", parse_mode="MarkdownV2")
        return ConversationHandler.END
    ctx.user_data["edit_field"] = field
    await query.edit_message_text(
        f"✏️ Nuovo valore per *{escape_md(field)}*:",
        parse_mode="MarkdownV2"
    )
    return EDIT_VALUE


async def edit_value(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    field = ctx.user_data.pop("edit_field")
    pid = ctx.user_data.pop("edit_pid")
    data = load_products()
    for p in data["products"]:
        if p["id"] == pid:
            if field == "price":
                try:
                    p[field] = round(float(raw.replace(",", ".")), 2)
                except ValueError:
                    await update.message.reply_text("❌ Prezzo non valido.")
                    return ConversationHandler.END
            elif field == "active":
                p[field] = raw.lower() in ("true", "1", "si", "sì", "yes")
            else:
                p[field] = raw
            break
    save_products(data)
    await update.message.reply_text(
        f"✅ Campo *{escape_md(field)}* aggiornato\\! Usa /deploy per pubblicare\\.",
        parse_mode="MarkdownV2"
    )
    return ConversationHandler.END


# ── /deploy ───────────────────────────────────────────────────────────────────

async def cmd_deploy(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("❌ Non sei autorizzato.")
        return
    msg = await update.message.reply_text("🚀 Avvio deploy su IPFS…")
    try:
        deployer = Deployer()
        result = await asyncio.get_event_loop().run_in_executor(None, deployer.deploy)
        text = (
            f"✅ *Deploy completato\\!*\n\n"
            f"📄 Pagina CID:\n`{escape_md(result['page_cid'])}`\n\n"
            f"📦 Prodotti CID:\n`{escape_md(result['products_cid'])}`\n\n"
            f"🌐 ENS: {escape_md(result.get('ens_status', 'non configurato'))}\n\n"
            f"🔗 [Apri su IPFS]({result['gateway_url']})"
        )
        await msg.edit_text(text, parse_mode="MarkdownV2", disable_web_page_preview=False)
    except Exception as e:
        log.exception("Deploy failed")
        await msg.edit_text(f"❌ Deploy fallito: {escape_md(str(e))}", parse_mode="MarkdownV2")


# ── /status ───────────────────────────────────────────────────────────────────

async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    status_file = Path("status.json")
    if not status_file.exists():
        await update.message.reply_text("ℹ️ Nessun deploy effettuato ancora. Usa /deploy.")
        return
    s = json.loads(status_file.read_text())
    text = (
        f"📊 *Stato attuale*\n\n"
        f"📄 Pagina CID:\n`{escape_md(s.get('page_cid','—'))}`\n\n"
        f"📦 Prodotti CID:\n`{escape_md(s.get('products_cid','—'))}`\n\n"
        f"🌐 ENS: {escape_md(s.get('ens_domain','—'))}\n"
        f"📡 ENS status: {escape_md(s.get('ens_status','—'))}\n\n"
        f"⏱️ Ultimo deploy: {escape_md(s.get('deployed_at','—'))}"
    )
    await update.message.reply_text(text, parse_mode="MarkdownV2")


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    add_conv = ConversationHandler(
        entry_points=[CommandHandler("add", cmd_add)],
        states={
            ADD_NAME:     [MessageHandler(filters.TEXT & ~filters.COMMAND, add_name)],
            ADD_DESC:     [MessageHandler(filters.TEXT, add_desc)],
            ADD_PRICE:    [MessageHandler(filters.TEXT & ~filters.COMMAND, add_price)],
            ADD_CURRENCY: [CallbackQueryHandler(add_currency_cb, pattern=r"^cur_")],
            ADD_CATEGORY: [MessageHandler(filters.TEXT, add_category)],
            ADD_EMOJI:    [MessageHandler(filters.TEXT, add_emoji)],
            ADD_IMAGE:    [MessageHandler(filters.TEXT, add_image)],
            ADD_URL:      [MessageHandler(filters.TEXT, add_url)],
            ADD_CONFIRM:  [CallbackQueryHandler(add_confirm_cb, pattern=r"^add_")],
        },
        fallbacks=[CommandHandler("cancel", add_cancel)],
    )

    edit_conv = ConversationHandler(
        entry_points=[CommandHandler("edit", cmd_edit)],
        states={
            EDIT_FIELD: [CallbackQueryHandler(edit_field_cb, pattern=r"^ef_")],
            EDIT_VALUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_value)],
        },
        fallbacks=[],
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("remove", cmd_remove))
    app.add_handler(CommandHandler("deploy", cmd_deploy))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(add_conv)
    app.add_handler(edit_conv)

    log.info("Bot avviato.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
