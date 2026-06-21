"""Telegram bot for admin product management.

Inline keyboards, conversation-based product creation,
file download (photo/video) and re-upload to Pinata IPFS.
"""
import os
import uuid
import logging
import asyncio
from datetime import datetime, timezone
from typing import Optional

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove, ReplyKeyboardMarkup, KeyboardButton
from telegram.constants import ParseMode, ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

from pinata import upload_to_ipfs
from backup_tasks import run_daily_backup, export_ipns_key, import_ipns_key
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ADMIN_IDS = {int(x.strip()) for x in os.environ.get("TELEGRAM_ADMIN_IDS", "").split(",") if x.strip()}

# Conversation states
(
    PROD_NAME,
    PROD_CATEGORY,
    PROD_PRICE,
    PROD_UNIT,
    PROD_DESCRIPTION,
    PROD_PHOTO,
    PROD_VIDEO,
    CAT_NAME,
    CAT_DESCRIPTION,
    DEL_PRODUCT,
    DEL_CATEGORY,
    EDIT_CAT_SELECT,
    EDIT_CAT_FIELD,
    EDIT_CAT_NAME,
    EDIT_CAT_PHOTO,
    INFO_DESC,
    INFO_LINK_LABEL,
    INFO_LINK_URL,
    PROD_SUBCATEGORY,
    SUB_NAME,
    SUB_RENAME,
    EDIT_PROD_SELECT,
    EDIT_PROD_FIELD,
    EDIT_PROD_DESC,
    EDIT_PROD_PRICE,
    EDIT_PROD_NAME,
    EDIT_PROD_PHOTO,
    EDIT_PROD_VIDEO,
    EDIT_PROD_CATEGORY,
    EDIT_PROD_SUBCATEGORY,
    FAQ_Q,
    FAQ_A,
    INFO_LINK_SECTION,
    INFO_LINK_SUBTITLE,
    BTN_RENAME,
    BADGE_EDIT,
    INFO_LINK_ICON,
    INFO_LINK_EDIT_ICON,
    INFO_LINK_EDIT_LABEL,
    INFO_LINK_EDIT_URL,
) = range(40)

# Global references set when bot starts
_db = None
_application: Optional[Application] = None
_publish_fn = None  # async callable to republish catalog after each change
_scheduler: Optional[AsyncIOScheduler] = None


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


# ---------------- Keyboards ----------------
# Persistent bottom shortcut bar — stays visible across all messages
SHORTCUT_LABELS = {
    "menu": "📋 Menu",
    "add_product": "➕ Prodotto",
    "list_products": "📦 Lista",
    "status": "🌐 Stato",
    "backup": "💾 Backup",
    "republish": "🔄 Aggiorna",
}


def persistent_keyboard():
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(SHORTCUT_LABELS["menu"]), KeyboardButton(SHORTCUT_LABELS["add_product"])],
            [KeyboardButton(SHORTCUT_LABELS["list_products"]), KeyboardButton(SHORTCUT_LABELS["status"])],
            [KeyboardButton(SHORTCUT_LABELS["backup"]), KeyboardButton(SHORTCUT_LABELS["republish"])],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Tocca un'azione...",
    )


def main_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Aggiungi Categoria", callback_data="add_category"),
         InlineKeyboardButton("➕ Aggiungi Prodotto", callback_data="add_product")],
        [InlineKeyboardButton("🗑️ Elimina Categoria", callback_data="delete_category"),
         InlineKeyboardButton("🗑️ Elimina Prodotto", callback_data="delete_product")],
        [InlineKeyboardButton("✏️ Modifica Prodotto", callback_data="edit_product"),
         InlineKeyboardButton("🔀 Ordina Prodotti", callback_data="order_products")],
        [InlineKeyboardButton("📋 Lista Categorie", callback_data="list_categories"),
         InlineKeyboardButton("📋 Lista Prodotti", callback_data="list_products")],
        [InlineKeyboardButton("🔍 Ricerca", callback_data="search")],
        [InlineKeyboardButton("💾 Backup DB", callback_data="do_backup"),
         InlineKeyboardButton("♻️ Ripristina DB", callback_data="restore_help")],
        [InlineKeyboardButton("⚙️ Avanzate", callback_data="advanced_menu")],
    ])


def advanced_menu_keyboard():
    """Menu avanzato: funzioni meno usate (modifica, info sito, ipfs, key, aiuto)."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Modifica Categoria", callback_data="edit_category")],
        [InlineKeyboardButton("📂 Sottocategorie", callback_data="sub_panel")],
        [InlineKeyboardButton("ℹ️ Info Sito", callback_data="info_panel")],
        [InlineKeyboardButton("🏷️ Badge Splash", callback_data="badge_panel")],
        [InlineKeyboardButton("🌐 Stato IPFS", callback_data="ipfs_status"),
         InlineKeyboardButton("🔄 Ripubblica", callback_data="republish")],
        [InlineKeyboardButton("☁️ Backup su IPFS", callback_data="backup_ipfs"),
         InlineKeyboardButton("🔑 Export Chiave IPNS", callback_data="export_key_btn")],
        [InlineKeyboardButton("ℹ️ Aiuto", callback_data="help")],
        [InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")],
    ])


def cancel_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Annulla", callback_data="cancel")]])


def unit_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Grammi (G)", callback_data="unit_G")],
        [InlineKeyboardButton("Pezzi (PZ)", callback_data="unit_PZ")],
        [InlineKeyboardButton("Chilogrammi (Kg)", callback_data="unit_Kg")],
        [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
    ])


def skip_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⏭️ Salta", callback_data="skip")],
        [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
    ])


# ---------------- Handlers ----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.message.reply_text(
            f"⛔ Accesso negato.\nIl tuo ID è: `{user.id}`\nContatta l'amministratore per essere autorizzato.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return
    # Remove any persistent keyboard left from previous sessions
    await update.message.reply_text(
        f"👋 Benvenuto *{user.first_name}*!",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode=ParseMode.MARKDOWN,
    )
    # Send the inline admin panel
    await update.message.reply_text(
        "🍝 *Pannello Admin — Menu IPFS*\n"
        "Gestisci il menu del tuo sito decentralizzato.\n\nScegli un'azione:",
        reply_markup=main_menu_keyboard(),
        parse_mode=ParseMode.MARKDOWN,
    )


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Accesso negato.")
        return

    data = query.data

    if data == "back_main":
        await query.edit_message_text("🍝 *Pannello Admin*\n\nScegli un'azione:",
                                       reply_markup=main_menu_keyboard(), parse_mode=ParseMode.MARKDOWN)

    elif data == "list_products":
        products = await _db.products.find({}, {"_id": 0}).sort("created_at", -1).to_list(50)
        if not products:
            text = "📦 Nessun prodotto presente."
        else:
            lines = ["📦 *Lista Prodotti*\n"]
            for p in products:
                stock = "✅" if p.get("in_stock", True) else "❌"
                lines.append(f"{stock} *{p['name']}* — €{p['price']:.2f}/{p['unit']}\n  _{p.get('category_name','')}_")
            text = "\n".join(lines)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN,
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))

    elif data == "list_categories":
        cats = await _db.categories.find({}, {"_id": 0}).to_list(100)
        if not cats:
            text = "📁 Nessuna categoria."
        else:
            text = "📁 *Categorie*\n\n" + "\n".join([f"• *{c['name']}* — _{c.get('description','')}_" for c in cats])
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN,
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))

    elif data == "ipfs_status":
        state = await _db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
        text = (
            "🌐 *Stato IPFS / IPNS*\n\n"
            f"🔑 IPNS:\n`{state.get('ipns_name', 'non ancora pubblicato')}`\n\n"
            f"📦 CID:\n`{state.get('cid', '—')}`\n\n"
            f"⏰ {state.get('updated_at', '—')}\n\n"
            "👉 Per ENS contenthash:\n"
            f"`ipns://{state.get('ipns_name', '')}`"
        )
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN,
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))

    elif data == "republish":
        await query.edit_message_text("⏳ Ripubblico su IPFS+IPNS...")
        await _publish_after_change(query.from_user.id, context)
        await context.bot.send_message(chat_id=query.from_user.id, text="✅ Fatto.",
                                        reply_markup=main_menu_keyboard())

    elif data == "do_backup":
        await query.answer("Invio backup...")
        # Reuse the same logic as the /backup command
        cats = await _db.categories.find({}, {"_id": 0}).to_list(10000)
        prods = await _db.products.find({}, {"_id": 0}).to_list(10000)
        state = await _db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
        import json as _json
        from io import BytesIO
        payload = _json.dumps({
            "version": 1, "exported_at": datetime.now(timezone.utc).isoformat(),
            "ipfs_state": state, "categories": cats, "products": prods,
        }, ensure_ascii=False, indent=2).encode("utf-8")
        bio = BytesIO(payload)
        bio.name = f"ilveropinko-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        await context.bot.send_document(
            chat_id=query.from_user.id, document=bio, filename=bio.name,
            caption=f"💾 Backup\n📦 {len(cats)} categorie · {len(prods)} prodotti\n"
                    "Reinviamelo con didascalia */restore* per ripristinare.",
            parse_mode=ParseMode.MARKDOWN,
        )

    elif data == "backup_ipfs":
        await query.answer("Eseguo backup IPFS...")
        await query.edit_message_text("☁️ Backup automatico in corso...")
        result = await run_daily_backup(_db, _application, [query.from_user.id])
        if result.get("ok"):
            await context.bot.send_message(query.from_user.id, "✅ Backup IPFS completato.", reply_markup=main_menu_keyboard())
        else:
            await context.bot.send_message(query.from_user.id, f"❌ Errore: {result.get('error')}", reply_markup=main_menu_keyboard())

    elif data == "export_key_btn":
        await query.answer()
        if query.message.chat.type != "private":
            await context.bot.send_message(query.from_user.id, "⛔ Esegui in chat privata col bot.")
            return
        await query.edit_message_text("🔐 Esporto la chiave IPNS...")
        try:
            key_bytes = await export_ipns_key()
            from io import BytesIO
            bio = BytesIO(key_bytes)
            bio.name = f"ipns-key-{datetime.now().strftime('%Y%m%d-%H%M%S')}.key"
            await context.bot.send_document(
                chat_id=query.from_user.id, document=bio, filename=bio.name,
                caption=(
                    "🔑 *Chiave IPNS*\n"
                    "⚠️ Conservala offline. Per ripristinare su altro server, "
                    "reinviamela con didascalia */import_key*."
                ),
                parse_mode=ParseMode.MARKDOWN,
            )
            await context.bot.send_message(query.from_user.id, "Fatto.", reply_markup=main_menu_keyboard())
        except Exception as e:
            await context.bot.send_message(query.from_user.id, f"❌ {e}", reply_markup=main_menu_keyboard())

    elif data == "help":
        text = ("ℹ️ *Guida*\n\n"
                "• *Aggiungi Prodotto* — flusso guidato\n"
                "• Foto/video → IPFS via Pinata\n"
                "• Ogni modifica = sito riaggiornato su IPFS+IPNS\n"
                "• *💾 Backup* — esporta tutto come file JSON\n"
                "• *☁️ Backup su IPFS* — pinna backup su IPFS e ricevi CID (giornaliero automatico alle 03:00 UTC)\n"
                "• *🔑 Export Chiave IPNS* — esporta la chiave per migrare il bot su altro server\n"
                "• Inviami un backup JSON con didascalia */restore* per ricostruire il DB\n"
                "• Inviami un .key con didascalia */import_key* per ripristinare l'IPNS\n"
                "• `/status` — vedi CID e IPNS attuali\n"
                "• `/republish` — forza ripubblicazione\n"
                "• `/backup_now` — esegui ora il backup IPFS\n\n"
                f"🌐 Sito: https://t.me/{os.environ.get('TELEGRAM_PUBLIC_HANDLE','')}")
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN,
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))


    elif data == "noop":
        pass

    elif data == "advanced_menu":
        await query.edit_message_text(
            "⚙️ *Funzioni avanzate*",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=advanced_menu_keyboard(),
        )

    elif data == "restore_help":
        await query.edit_message_text(
            "♻️ *Ripristina DB*\n\n"
            "Per ripristinare il database, inviami il file di backup JSON "
            "(quello scaricato con 💾 Backup DB) con la *didascalia*:\n\n"
            "`/restore`\n\n"
            "Tutti i dati attuali verranno *sostituiti* con quelli del backup.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]),
        )

    elif data == "search":
        context.user_data["awaiting_search"] = True
        await query.edit_message_text(
            "🔍 *Ricerca prodotti*\n\n"
            "Invia ora una parola chiave (nome o parte del nome) per cercare nel catalogo.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]),
        )


async def search_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle a search query sent right after the user pressed 🔍 Ricerca."""
    if not context.user_data.get("awaiting_search"):
        return  # not in search mode → ignore (let other handlers process)
    context.user_data.pop("awaiting_search", None)
    user = update.effective_user
    if not is_admin(user.id):
        return
    q = (update.message.text or "").strip()
    if len(q) < 1:
        await update.message.reply_text("⚠️ Inserisci una parola da cercare.", reply_markup=main_menu_keyboard())
        return
    import re
    regex = {"$regex": re.escape(q), "$options": "i"}
    prods = await _db.products.find(
        {"$or": [{"name": regex}, {"description": regex}, {"category_name": regex}]},
        {"_id": 0},
    ).limit(30).to_list(30)
    if not prods:
        await update.message.reply_text(
            f"🔍 Nessun prodotto contiene «{q}».",
            reply_markup=main_menu_keyboard(),
        )
        return
    lines = [f"🔍 <b>Risultati per «{_html_escape(q)}»</b> ({len(prods)})\n"]
    for p in prods:
        stock = "✅" if p.get("in_stock", True) else "❌"
        lines.append(
            f"{stock} <b>{_html_escape(p['name'])}</b> — €{p['price']:.2f}/{_html_escape(p['unit'])}\n"
            f"   <i>{_html_escape(p.get('category_name',''))}</i>"
        )
    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(),
    )


# -------- Subcategories Management --------

def _sub_cancel_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Annulla", callback_data="cancel")]])


async def sub_panel_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show list of categories to pick which one to manage."""
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    cats = await _db.categories.find({}, {"_id": 0, "id": 1, "name": 1}).sort("created_at", 1).to_list(200)
    if not cats:
        await query.edit_message_text(
            "📂 Nessuna categoria. Aggiungine una prima.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="advanced_menu")]]),
        )
        return
    buttons = []
    for c in cats:
        n_subs = await _db.subcategories.count_documents({"category_id": c["id"]})
        buttons.append([InlineKeyboardButton(f"{c['name']} ({n_subs} sotto)", callback_data=f"sub_for_{c['id']}")])
    buttons.append([InlineKeyboardButton("⬅️ Indietro", callback_data="advanced_menu")])
    await query.edit_message_text(
        "📂 *Gestione Sottocategorie*\n\nScegli la *categoria* da gestire:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def sub_list_for_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    cat_id = query.data.replace("sub_for_", "")
    cat = await _db.categories.find_one({"id": cat_id}, {"_id": 0, "name": 1})
    if not cat:
        await query.edit_message_text("❌ Categoria non trovata.")
        return
    context.user_data["sub_cat_id"] = cat_id
    context.user_data["sub_cat_name"] = cat["name"]
    subs = await _db.subcategories.find({"category_id": cat_id}, {"_id": 0}).sort("sort_order", 1).to_list(200)
    buttons = []
    for i, s in enumerate(subs):
        # Each sub: name + actions row
        buttons.append([
            InlineKeyboardButton(f"↑", callback_data=f"sub_up_{s['id']}") if i > 0 else InlineKeyboardButton(" ", callback_data="noop"),
            InlineKeyboardButton(f"↓", callback_data=f"sub_dn_{s['id']}") if i < len(subs) - 1 else InlineKeyboardButton(" ", callback_data="noop"),
            InlineKeyboardButton(f"✏️ {s['name'][:20]}", callback_data=f"sub_rn_{s['id']}"),
            InlineKeyboardButton("🗑️", callback_data=f"sub_del_{s['id']}"),
        ])
    buttons.append([InlineKeyboardButton("➕ Aggiungi sottocategoria", callback_data="sub_add")])
    buttons.append([InlineKeyboardButton("⬅️ Indietro", callback_data="sub_panel")])
    text = (
        f"📂 *{cat['name']}* — *{len(subs)}* sottocategorie\n\n"
        "Usa ↑ ↓ per riordinare, ✏️ per rinominare, 🗑️ per eliminare."
    )
    if not subs:
        text += "\n\n_Nessuna sottocategoria ancora. Tocca '➕ Aggiungi'._"
    await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons))


async def sub_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    if not context.user_data.get("sub_cat_id"):
        await query.message.reply_text("⚠️ Seleziona prima una categoria.")
        return ConversationHandler.END
    cat_name = context.user_data.get("sub_cat_name", "")
    await query.message.reply_text(
        f"➕ Nuova sottocategoria per *{cat_name}*\n\nInvia il *nome* (es. Weed, Hash, Vape Pen):",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_sub_cancel_kb(),
    )
    return SUB_NAME


async def sub_add_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()[:40]
    cat_id = context.user_data.get("sub_cat_id")
    if not cat_id:
        return ConversationHandler.END
    last = await _db.subcategories.find({"category_id": cat_id}, {"sort_order": 1}).sort("sort_order", -1).limit(1).to_list(1)
    next_order = (last[0]["sort_order"] + 1) if last else 0
    doc = {
        "id": str(uuid.uuid4()),
        "name": name,
        "category_id": cat_id,
        "sort_order": next_order,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await _db.subcategories.insert_one(doc)
    await update.message.reply_text(f"✅ Sottocategoria *{name}* aggiunta.", parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def sub_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    sub_id = query.data.replace("sub_del_", "")
    sub = await _db.subcategories.find_one({"id": sub_id}, {"_id": 0, "category_id": 1, "name": 1})
    if not sub:
        return
    await _db.subcategories.delete_one({"id": sub_id})
    # Detach products from this subcategory (they remain in the parent category)
    await _db.products.update_many(
        {"subcategory_id": sub_id},
        {"$set": {"subcategory_id": None, "subcategory_name": ""}},
    )
    # Reload panel for the same category
    context.user_data["sub_cat_id"] = sub["category_id"]
    query.data = f"sub_for_{sub['category_id']}"
    await sub_list_for_category(update, context)
    await _publish_after_change(query.message.chat_id, context)


async def sub_move(update: Update, context: ContextTypes.DEFAULT_TYPE, direction: int):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    prefix = "sub_up_" if direction == -1 else "sub_dn_"
    sub_id = query.data.replace(prefix, "")
    sub = await _db.subcategories.find_one({"id": sub_id}, {"_id": 0})
    if not sub:
        return
    cat_id = sub["category_id"]
    subs = await _db.subcategories.find({"category_id": cat_id}, {"_id": 0}).sort("sort_order", 1).to_list(200)
    idx = next((i for i, s in enumerate(subs) if s["id"] == sub_id), -1)
    new_idx = idx + direction
    if 0 <= new_idx < len(subs):
        # Swap sort_order between current and target
        await _db.subcategories.update_one({"id": sub_id}, {"$set": {"sort_order": subs[new_idx]["sort_order"]}})
        await _db.subcategories.update_one({"id": subs[new_idx]["id"]}, {"$set": {"sort_order": subs[idx]["sort_order"]}})
        await _publish_after_change(query.message.chat_id, context)
    context.user_data["sub_cat_id"] = cat_id
    query.data = f"sub_for_{cat_id}"
    await sub_list_for_category(update, context)


async def sub_move_up(update, context): await sub_move(update, context, -1)
async def sub_move_down(update, context): await sub_move(update, context, +1)


async def sub_rename_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    sub_id = query.data.replace("sub_rn_", "")
    sub = await _db.subcategories.find_one({"id": sub_id}, {"_id": 0})
    if not sub:
        return ConversationHandler.END
    context.user_data["rename_sub_id"] = sub_id
    context.user_data["sub_cat_id"] = sub["category_id"]
    await query.message.reply_text(
        f"✏️ Invia il *nuovo nome* per «{sub['name']}»:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_sub_cancel_kb(),
    )
    return SUB_RENAME


async def sub_rename_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_name = update.message.text.strip()[:40]
    sub_id = context.user_data.get("rename_sub_id")
    if sub_id:
        await _db.subcategories.update_one({"id": sub_id}, {"$set": {"name": new_name}})
        # Also update products that reference this sub
        await _db.products.update_many({"subcategory_id": sub_id}, {"$set": {"subcategory_name": new_name}})
    await update.message.reply_text(f"✅ Rinominato in *{new_name}*.", parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


# -------- Add Product Conversation --------
async def add_product_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    context.user_data.clear()
    await query.message.reply_text("📝 *Nuovo Prodotto*\n\nQual è il *nome* del prodotto?",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard())
    return PROD_NAME


async def prod_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["name"] = update.message.text.strip()
    # Show categories
    cats = await _db.categories.find({}, {"_id": 0}).to_list(100)
    if not cats:
        await update.message.reply_text("❌ Nessuna categoria! Aggiungine una prima.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    buttons = [[InlineKeyboardButton(c["name"], callback_data=f"cat_{c['id']}")] for c in cats]
    buttons.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    await update.message.reply_text("📂 Scegli la *categoria*:", parse_mode=ParseMode.MARKDOWN,
                                     reply_markup=InlineKeyboardMarkup(buttons))
    return PROD_CATEGORY


async def prod_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    cat_id = query.data.replace("cat_", "")
    cat = await _db.categories.find_one({"id": cat_id}, {"_id": 0})
    if not cat:
        await query.edit_message_text("❌ Categoria non trovata.")
        return ConversationHandler.END
    context.user_data["category_id"] = cat_id
    context.user_data["category_name"] = cat["name"]
    context.user_data["subcategory_id"] = None
    context.user_data["subcategory_name"] = ""
    # Check if this category has subcategories — if yes, ask for one
    subs = await _db.subcategories.find({"category_id": cat_id}, {"_id": 0}).sort("sort_order", 1).to_list(200)
    if subs:
        kb = [[InlineKeyboardButton(s["name"], callback_data=f"psub_{s['id']}")] for s in subs]
        kb.append([InlineKeyboardButton("— Nessuna —", callback_data="psub_none")])
        kb.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
        await query.message.reply_text(
            f"✅ Categoria: *{cat['name']}*\n\n📂 Scegli la *sottocategoria*:",
            parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(kb),
        )
        return PROD_SUBCATEGORY
    await query.message.reply_text(
        f"✅ Categoria: *{cat['name']}*\n\n⚖️ Scegli l'*unità di vendita*:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=unit_keyboard(),
    )
    return PROD_UNIT


async def prod_subcategory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    raw = query.data.replace("psub_", "")
    if raw == "none":
        context.user_data["subcategory_id"] = None
        context.user_data["subcategory_name"] = ""
        await query.message.reply_text(
            "⚖️ Scegli l'*unità di vendita*:",
            parse_mode=ParseMode.MARKDOWN, reply_markup=unit_keyboard(),
        )
        return PROD_UNIT
    sub = await _db.subcategories.find_one({"id": raw}, {"_id": 0, "name": 1})
    if not sub:
        await query.edit_message_text("❌ Sottocategoria non trovata.")
        return ConversationHandler.END
    context.user_data["subcategory_id"] = raw
    context.user_data["subcategory_name"] = sub["name"]
    await query.message.reply_text(
        f"✅ Sottocategoria: *{sub['name']}*\n\n⚖️ Scegli l'*unità di vendita*:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=unit_keyboard(),
    )
    return PROD_UNIT


async def prod_unit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    unit = query.data.replace("unit_", "")
    context.user_data["unit"] = unit
    await query.message.reply_text(
        f"✅ Unità: *{unit}*\n\n💶 *Prezzo*\n\n"
        f"• Per *un solo prezzo*, invia il numero (es. `12.50`)\n\n"
        f"• Per *più tagli*, invia una riga per taglio nel formato `<taglia> <prezzo>`. Esempi:\n"
        f"```\n100 10\n200 18\n500 40\n1000 70\n```\n"
        f"(la taglia sarà mostrata con l'unità *{unit}*)",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return PROD_PRICE


def _parse_price_input(text: str, unit: str):
    """Parse user price input.
    Returns (price: float, variants: list|None).
    - Single number → (price, None)
    - Multi-line "<size> <price>" → (first_price, [{label, price}, ...])
    Raises ValueError if invalid.
    """
    text = text.strip().replace(",", ".")
    # Try single number first
    try:
        return float(text), None
    except ValueError:
        pass
    # Multi-variant parse
    variants = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            raise ValueError(f"riga non valida: '{line}' (atteso: <taglia> <prezzo>)")
        size_token = parts[0]
        price_token = parts[-1].replace(",", ".")
        try:
            price_val = float(price_token)
        except ValueError as e:
            raise ValueError(f"prezzo non valido in '{line}'") from e
        label = f"{size_token} {unit}"
        variants.append({"label": label, "price": price_val})
    if not variants:
        raise ValueError("nessuna variante riconosciuta")
    return variants[0]["price"], variants


async def prod_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    unit = context.user_data.get("unit", "PZ")
    try:
        price, variants = _parse_price_input(text, unit)
    except ValueError as e:
        await update.message.reply_text(
            f"⚠️ {e}\n\nRiprova: un numero, o più righe `<taglia> <prezzo>`.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return PROD_PRICE
    context.user_data["price"] = price
    context.user_data["variants"] = variants
    if variants:
        lines = [f"✅ *Tagli registrati ({len(variants)}):*"]
        for v in variants:
            lines.append(f"• {v['label']} → €{v['price']:.2f}")
        summary = "\n".join(lines)
    else:
        summary = f"✅ Prezzo: *€{price:.2f}/{unit}*"
    await update.message.reply_text(
        f"{summary}\n\n✍️ Inserisci una *descrizione* (o premi Salta):",
        parse_mode=ParseMode.MARKDOWN, reply_markup=skip_keyboard(),
    )
    return PROD_DESCRIPTION


async def prod_description_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["description"] = update.message.text.strip()
    await update.message.reply_text("📸 Ora invia la *foto* del prodotto (o premi Salta):",
                                     parse_mode=ParseMode.MARKDOWN, reply_markup=skip_keyboard())
    return PROD_PHOTO


async def prod_description_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data["description"] = ""
    await query.message.reply_text("📸 Ora invia la *foto* del prodotto (o premi Salta):",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=skip_keyboard())
    return PROD_PHOTO


async def prod_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    # Conferma immediata + typing indicator → l'utente vede il bot reattivo
    await msg.reply_text("📥 Foto ricevuta, carico su IPFS...")
    try:
        await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.UPLOAD_PHOTO)
    except Exception:
        pass
    try:
        if msg.photo:
            file_obj = await msg.photo[-1].get_file()
            ext = "jpg"
            content_type = "image/jpeg"
        elif msg.document and msg.document.mime_type and msg.document.mime_type.startswith("image/"):
            file_obj = await msg.document.get_file()
            ext = msg.document.mime_type.split("/")[-1]
            content_type = msg.document.mime_type
        else:
            await msg.reply_text("⚠️ Invia un'immagine valida.")
            return PROD_PHOTO

        data = await file_obj.download_as_bytearray()
        filename = f"{uuid.uuid4().hex}.{ext}"
        result = await upload_to_ipfs(bytes(data), filename, content_type)
        context.user_data["photo_url"] = result["url"]
        context.user_data["photo_cid"] = result["cid"]
        await msg.reply_text(
            "✅ Foto su IPFS!\n\n🎥 Ora invia il *video* (o premi Salta):",
            parse_mode=ParseMode.MARKDOWN, reply_markup=skip_keyboard(),
        )
        return PROD_VIDEO
    except Exception as e:
        logger.exception("Photo upload failed")
        await msg.reply_text(f"❌ Errore: {e}\nRiprova o premi Salta.", reply_markup=skip_keyboard())
        return PROD_PHOTO


async def prod_photo_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data["photo_url"] = None
    context.user_data["photo_cid"] = None
    await query.message.reply_text("🎥 Ora invia il *video* (o premi Salta):",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=skip_keyboard())
    return PROD_VIDEO


async def prod_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    await msg.reply_text("📥 Video ricevuto, carico su IPFS... (può richiedere fino a 1 minuto)")
    try:
        await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.UPLOAD_VIDEO)
    except Exception:
        pass
    try:
        if msg.video:
            file_obj = await msg.video.get_file()
            content_type = msg.video.mime_type or "video/mp4"
            ext = content_type.split("/")[-1]
        elif msg.document and msg.document.mime_type and msg.document.mime_type.startswith("video/"):
            file_obj = await msg.document.get_file()
            content_type = msg.document.mime_type
            ext = content_type.split("/")[-1]
        else:
            await msg.reply_text("⚠️ Invia un video valido.")
            return PROD_VIDEO

        data = await file_obj.download_as_bytearray()
        try:
            await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.UPLOAD_VIDEO)
        except Exception:
            pass
        filename = f"{uuid.uuid4().hex}.{ext}"
        result = await upload_to_ipfs(bytes(data), filename, content_type)
        context.user_data["video_url"] = result["url"]
        context.user_data["video_cid"] = result["cid"]
        await msg.reply_text("✅ Video su IPFS!")
        return await save_product(update, context)
    except Exception as e:
        logger.exception("Video upload failed")
        await msg.reply_text(f"❌ Errore: {e}\nRiprova o premi Salta.", reply_markup=skip_keyboard())
        return PROD_VIDEO


async def prod_video_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data["video_url"] = None
    context.user_data["video_cid"] = None
    return await save_product(update, context)


async def save_product(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    product = {
        "id": str(uuid.uuid4()),
        "name": d.get("name"),
        "category_id": d.get("category_id"),
        "category_name": d.get("category_name", ""),
        "subcategory_id": d.get("subcategory_id"),
        "subcategory_name": d.get("subcategory_name", ""),
        "description": d.get("description", ""),
        "price": d.get("price", 0.0),
        "unit": d.get("unit", "PZ"),
        "variants": d.get("variants") or None,
        "photo_url": d.get("photo_url"),
        "photo_cid": d.get("photo_cid"),
        "video_url": d.get("video_url"),
        "video_cid": d.get("video_cid"),
        "in_stock": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await _db.products.insert_one(product)
    product.pop("_id", None)

    # Auto-publish to IPFS+IPNS
    chat_id_for_notify = (update.callback_query.message.chat_id if update.callback_query else update.message.chat_id)
    await _publish_after_change(chat_id_for_notify, context)

    variants = product.get("variants") or []
    if variants:
        price_line = "💶 Tagli:\n" + "\n".join([f"  • {v['label']} → €{v['price']:.2f}" for v in variants])
    else:
        price_line = f"💶 €{product['price']:.2f}/{product['unit']}"

    summary = (f"✅ *Prodotto Creato!*\n\n"
               f"📦 *{product['name']}*\n"
               f"📂 {product['category_name']}\n"
               f"{price_line}\n"
               f"📸 {'IPFS ✓' if product['photo_url'] else '—'}  "
               f"🎥 {'IPFS ✓' if product['video_url'] else '—'}")

    if update.callback_query:
        await update.callback_query.message.reply_text(summary, parse_mode=ParseMode.MARKDOWN,
                                                       reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text(summary, parse_mode=ParseMode.MARKDOWN,
                                         reply_markup=main_menu_keyboard())
    context.user_data.clear()
    return ConversationHandler.END


# -------- Add Category --------
async def add_category_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    context.user_data.clear()
    await query.message.reply_text("📂 *Nuova Categoria*\n\nNome della categoria?",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard())
    return CAT_NAME


async def cat_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["cat_name"] = update.message.text.strip()
    await update.message.reply_text("✍️ Breve descrizione (o premi Salta):",
                                     reply_markup=skip_keyboard())
    return CAT_DESCRIPTION


async def cat_description(update: Update, context: ContextTypes.DEFAULT_TYPE):
    desc = update.message.text.strip()
    return await save_category(update, context, desc)


async def cat_description_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    return await save_category(update, context, "")


async def save_category(update, context, desc):
    name = context.user_data.get("cat_name")
    cat = {
        "id": str(uuid.uuid4()),
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "description": desc,
        "icon": "Package",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await _db.categories.insert_one(cat)
    await _publish_after_change(update.callback_query.message.chat_id if update.callback_query else update.message.chat_id, context)
    text = f"✅ Categoria *{name}* creata!"
    if update.callback_query:
        await update.callback_query.message.reply_text(text, parse_mode=ParseMode.MARKDOWN,
                                                       reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN,
                                         reply_markup=main_menu_keyboard())
    context.user_data.clear()
    return ConversationHandler.END


# -------- Delete Product --------
async def delete_product_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    products = await _db.products.find({}, {"_id": 0}).sort("created_at", -1).to_list(50)
    if not products:
        await query.edit_message_text("📦 Nessun prodotto da eliminare.",
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))
        return ConversationHandler.END
    buttons = [[InlineKeyboardButton(f"🗑️ {p['name']} (€{p['price']:.2f})", callback_data=f"delp_{p['id']}")] for p in products]
    buttons.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    await query.message.reply_text("🗑️ Quale prodotto eliminare?", reply_markup=InlineKeyboardMarkup(buttons))
    return DEL_PRODUCT


async def delete_product_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    pid = query.data.replace("delp_", "")
    res = await _db.products.delete_one({"id": pid})
    text = "✅ Prodotto eliminato." if res.deleted_count else "❌ Prodotto non trovato."
    await query.message.reply_text(text, reply_markup=main_menu_keyboard())
    if res.deleted_count:
        await _publish_after_change(query.message.chat_id, context)
    return ConversationHandler.END


# ─────────────────────── Edit Product (descrizione / prezzo) ───────────────────────

async def edit_product_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    products = await _db.products.find({}, {"_id": 0}).sort("created_at", -1).to_list(50)
    if not products:
        await query.edit_message_text(
            "📦 Nessun prodotto da modificare.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]),
        )
        return ConversationHandler.END
    buttons = [
        [InlineKeyboardButton(f"✏️ {p['name']} (€{p['price']:.2f})", callback_data=f"editp_{p['id']}")]
        for p in products
    ]
    buttons.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    await query.message.reply_text(
        "✏️ *Quale prodotto vuoi modificare?*",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return EDIT_PROD_SELECT


def _edit_prod_field_keyboard(in_stock: bool = True):
    stock_label = "❌ Segna come esaurito" if in_stock else "✅ Segna come disponibile"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📝 Nome", callback_data="editpf_name")],
        [InlineKeyboardButton("✍️ Descrizione", callback_data="editpf_desc")],
        [InlineKeyboardButton("💶 Prezzo / Tagli", callback_data="editpf_price")],
        [InlineKeyboardButton("📸 Foto", callback_data="editpf_photo"),
         InlineKeyboardButton("🎥 Video", callback_data="editpf_video")],
        [InlineKeyboardButton("🏷️ Badge", callback_data="editpf_badge")],
        [InlineKeyboardButton("📁 Sposta in altra Categoria", callback_data="editpf_move")],
        [InlineKeyboardButton(stock_label, callback_data="editpf_stock")],
        [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
    ])


PRODUCT_BADGES = {
    "top": "🔥 Top Seller",
    "new": "✨ Nuovo",
    "low": "⚠️ Poca disponibilità",
    "available": "✅ Disponibile",
    "promo": "🏷️ In Offerta",
}


def _badge_picker_keyboard():
    rows = [[InlineKeyboardButton(label, callback_data=f"badgep_{code}")]
            for code, label in PRODUCT_BADGES.items()]
    rows.append([InlineKeyboardButton("🗑️ Rimuovi badge", callback_data="badgep_none")])
    rows.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    return InlineKeyboardMarkup(rows)


async def edit_product_select(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    pid = query.data.replace("editp_", "")
    prod = await _db.products.find_one({"id": pid}, {"_id": 0})
    if not prod:
        await query.message.reply_text("❌ Prodotto non trovato.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    context.user_data["edit_prod_id"] = pid
    context.user_data["edit_prod_unit"] = prod.get("unit", "PZ")
    in_stock = prod.get("in_stock", True)
    desc = prod.get("description") or "_(vuota)_"
    variants = prod.get("variants") or []
    if variants:
        price_summary = "\n".join([f"• {v['label']} → €{v['price']:.2f}" for v in variants])
    else:
        price_summary = f"€{prod['price']:.2f}/{prod['unit']}"
    has_photo = "✅" if prod.get("photo_url") else "—"
    has_video = "✅" if prod.get("video_url") else "—"
    stock_emoji = "✅ Disponibile" if in_stock else "❌ Esaurito"
    await query.message.reply_text(
        f"✏️ *{prod['name']}*\n\n"
        f"📝 Descrizione: {desc}\n\n"
        f"💶 Prezzo:\n{price_summary}\n\n"
        f"📸 Foto: {has_photo}  🎥 Video: {has_video}\n"
        f"📁 Categoria: _{prod.get('category_name','—')}_\n"
        f"📦 Stato: {stock_emoji}\n\n"
        f"Cosa vuoi modificare?",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_edit_prod_field_keyboard(in_stock=in_stock),
    )
    return EDIT_PROD_FIELD


async def edit_product_field(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    field = query.data.replace("editpf_", "")
    pid = context.user_data.get("edit_prod_id")
    if field == "name":
        await query.message.reply_text(
            "📝 Invia il *nuovo nome* del prodotto.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
        )
        return EDIT_PROD_NAME
    if field == "desc":
        await query.message.reply_text(
            "✍️ Invia la *nuova descrizione* (testo libero).\n"
            "Premi /cancel per annullare.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
        )
        return EDIT_PROD_DESC
    if field == "price":
        unit = context.user_data.get("edit_prod_unit", "PZ")
        await query.message.reply_text(
            f"💶 *Nuovo prezzo*\n\n"
            f"• Per *un solo prezzo*, invia un numero (es. `12.50`)\n\n"
            f"• Per *più tagli*, una riga `<taglia> <prezzo>`. Es:\n"
            f"```\n100 10\n200 18\n500 40\n```\n"
            f"(unità: *{unit}*)",
            parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
        )
        return EDIT_PROD_PRICE
    if field == "photo":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑️ Rimuovi foto", callback_data="editpf_photo_del")],
            [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
        ])
        await query.message.reply_text(
            "📸 *Modifica foto*\n\n"
            "Invia la *nuova foto* per sostituire quella esistente,\n"
            "oppure premi 🗑️ *Rimuovi foto*.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=kb,
        )
        return EDIT_PROD_PHOTO
    if field == "video":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑️ Rimuovi video", callback_data="editpf_video_del")],
            [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
        ])
        await query.message.reply_text(
            "🎥 *Modifica video*\n\n"
            "Invia il *nuovo video* per sostituire quello esistente,\n"
            "oppure premi 🗑️ *Rimuovi video*.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=kb,
        )
        return EDIT_PROD_VIDEO
    if field == "move":
        cats = await _db.categories.find({}, {"_id": 0}).to_list(100)
        if not cats:
            await query.message.reply_text("❌ Nessuna categoria disponibile.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        buttons = [[InlineKeyboardButton(f"📁 {c['name']}", callback_data=f"editpc_{c['id']}")] for c in cats]
        buttons.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
        await query.message.reply_text(
            "📁 *Sposta prodotto*\n\nIn quale categoria vuoi spostarlo?",
            parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons),
        )
        return EDIT_PROD_CATEGORY
    if field == "stock":
        if not pid:
            await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        prod = await _db.products.find_one({"id": pid}, {"_id": 0})
        if not prod:
            await query.message.reply_text("❌ Prodotto non trovato.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        new_state = not prod.get("in_stock", True)
        await _db.products.update_one({"id": pid}, {"$set": {"in_stock": new_state}})
        msg = "✅ Prodotto segnato come *disponibile*." if new_state else "❌ Prodotto segnato come *esaurito*."
        await query.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
        await _publish_after_change(query.message.chat_id, context)
        return ConversationHandler.END
    if field == "photo_del":
        if not pid:
            await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        await _db.products.update_one({"id": pid}, {"$set": {"photo_url": None, "photo_cid": None}})
        await query.message.reply_text("🗑️ Foto rimossa.", reply_markup=main_menu_keyboard())
        await _publish_after_change(query.message.chat_id, context)
        return ConversationHandler.END
    if field == "video_del":
        if not pid:
            await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        await _db.products.update_one({"id": pid}, {"$set": {"video_url": None, "video_cid": None}})
        await query.message.reply_text("🗑️ Video rimosso.", reply_markup=main_menu_keyboard())
        await _publish_after_change(query.message.chat_id, context)
        return ConversationHandler.END
    if field == "badge":
        if not pid:
            await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        prod = await _db.products.find_one({"id": pid}, {"_id": 0})
        current = prod.get("badge") if prod else None
        current_label = PRODUCT_BADGES.get(current, "_(nessuno)_") if current else "_(nessuno)_"
        await query.message.reply_text(
            f"🏷️ *Badge prodotto*\n\nAttuale: {current_label}\n\nScegli un badge:",
            parse_mode=ParseMode.MARKDOWN, reply_markup=_badge_picker_keyboard(),
        )
        return EDIT_PROD_FIELD
    if query.data and query.data.startswith("badgep_"):
        code = query.data.replace("badgep_", "")
        if not pid:
            await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        if code == "none":
            await _db.products.update_one({"id": pid}, {"$unset": {"badge": ""}})
            await query.message.reply_text("🗑️ Badge rimosso.", reply_markup=main_menu_keyboard())
        elif code in PRODUCT_BADGES:
            await _db.products.update_one({"id": pid}, {"$set": {"badge": code}})
            await query.message.reply_text(
                f"✅ Badge aggiornato: *{PRODUCT_BADGES[code]}*",
                parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard(),
            )
        else:
            await query.message.reply_text("❌ Badge non valido.", reply_markup=main_menu_keyboard())
        await _publish_after_change(query.message.chat_id, context)
        return ConversationHandler.END
    await query.message.reply_text("❌ Campo sconosciuto.", reply_markup=main_menu_keyboard())
    return ConversationHandler.END


async def edit_product_name_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    new_name = (update.message.text or "").strip()
    if not new_name:
        await update.message.reply_text("⚠️ Nome non valido.", reply_markup=cancel_keyboard())
        return EDIT_PROD_NAME
    await _db.products.update_one({"id": pid}, {"$set": {"name": new_name}})
    await update.message.reply_text(f"✅ Nome aggiornato: *{new_name}*",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def edit_product_photo_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    msg = update.message
    await msg.reply_text("📥 Foto ricevuta, carico su IPFS...")
    try:
        await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.UPLOAD_PHOTO)
    except Exception:
        pass
    try:
        if msg.photo:
            file_obj = await msg.photo[-1].get_file()
            ext = "jpg"
            content_type = "image/jpeg"
        elif msg.document and msg.document.mime_type and msg.document.mime_type.startswith("image/"):
            file_obj = await msg.document.get_file()
            ext = msg.document.mime_type.split("/")[-1]
            content_type = msg.document.mime_type
        else:
            await msg.reply_text("⚠️ Invia un'immagine valida.")
            return EDIT_PROD_PHOTO
        data = await file_obj.download_as_bytearray()
        filename = f"{uuid.uuid4().hex}.{ext}"
        result = await upload_to_ipfs(bytes(data), filename, content_type)
        await _db.products.update_one({"id": pid}, {"$set": {"photo_url": result["url"], "photo_cid": result["cid"]}})
        await msg.reply_text("✅ Foto aggiornata!", reply_markup=main_menu_keyboard())
        await _publish_after_change(msg.chat_id, context)
        return ConversationHandler.END
    except Exception as e:
        logger.exception("Edit photo upload failed")
        await msg.reply_text(f"❌ Errore: {e}\nRiprova o premi Annulla.", reply_markup=cancel_keyboard())
        return EDIT_PROD_PHOTO


async def edit_product_video_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    msg = update.message
    await msg.reply_text("📥 Video ricevuto, carico su IPFS...")
    try:
        await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.UPLOAD_VIDEO)
    except Exception:
        pass
    try:
        if msg.video:
            file_obj = await msg.video.get_file()
            ext = "mp4"
            content_type = "video/mp4"
        elif msg.document and msg.document.mime_type and msg.document.mime_type.startswith("video/"):
            file_obj = await msg.document.get_file()
            ext = msg.document.mime_type.split("/")[-1]
            content_type = msg.document.mime_type
        else:
            await msg.reply_text("⚠️ Invia un video valido.")
            return EDIT_PROD_VIDEO
        data = await file_obj.download_as_bytearray()
        filename = f"{uuid.uuid4().hex}.{ext}"
        result = await upload_to_ipfs(bytes(data), filename, content_type)
        await _db.products.update_one({"id": pid}, {"$set": {"video_url": result["url"], "video_cid": result["cid"]}})
        await msg.reply_text("✅ Video aggiornato!", reply_markup=main_menu_keyboard())
        await _publish_after_change(msg.chat_id, context)
        return ConversationHandler.END
    except Exception as e:
        logger.exception("Edit video upload failed")
        await msg.reply_text(f"❌ Errore: {e}\nRiprova o premi Annulla.", reply_markup=cancel_keyboard())
        return EDIT_PROD_VIDEO


async def edit_product_category_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    cid = query.data.replace("editpc_", "")
    cat = await _db.categories.find_one({"id": cid}, {"_id": 0})
    if not cat:
        await query.message.reply_text("❌ Categoria non trovata.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    # Detach from any old subcategory (potrebbe non esistere nella nuova categoria)
    await _db.products.update_one({"id": pid}, {"$set": {
        "category_id": cat["id"],
        "category_slug": cat.get("slug", ""),
        "category_name": cat["name"],
        "subcategory_id": None,
        "subcategory_name": None,
    }})
    # Show subcategories of the new category (optional)
    subs = await _db.subcategories.find({"category_id": cid}, {"_id": 0}).sort("sort_order", 1).to_list(100)
    if not subs:
        await query.message.reply_text(
            f"✅ Spostato in *{cat['name']}*.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard(),
        )
        await _publish_after_change(query.message.chat_id, context)
        return ConversationHandler.END
    buttons = [[InlineKeyboardButton(f"📂 {s['name']}", callback_data=f"editps_{s['id']}")] for s in subs]
    buttons.append([InlineKeyboardButton("⏭️ Nessuna sottocategoria", callback_data="editps_none")])
    await query.message.reply_text(
        f"✅ Categoria aggiornata: *{cat['name']}*\n\nScegli una sottocategoria (opzionale):",
        parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons),
    )
    return EDIT_PROD_SUBCATEGORY


async def edit_product_subcategory_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await query.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    raw = query.data.replace("editps_", "")
    if raw == "none":
        await query.message.reply_text("✅ Spostamento completato (nessuna sottocategoria).",
                                       reply_markup=main_menu_keyboard())
    else:
        sub = await _db.subcategories.find_one({"id": raw}, {"_id": 0})
        if not sub:
            await query.message.reply_text("❌ Sottocategoria non trovata.", reply_markup=main_menu_keyboard())
            return ConversationHandler.END
        await _db.products.update_one({"id": pid}, {"$set": {
            "subcategory_id": sub["id"],
            "subcategory_name": sub["name"],
        }})
        await query.message.reply_text(f"✅ Sottocategoria: *{sub['name']}*",
                                       parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(query.message.chat_id, context)
    return ConversationHandler.END


# ─────────────────────── Ordina Prodotti (frecce ⬆️⬇️) ───────────────────────

async def _order_products_render(query, context):
    """Render the products list with ⬆️⬇️ arrows for reordering."""
    cat_id = context.user_data.get("order_cat_id")
    if cat_id:
        prods = await _db.products.find({"category_id": cat_id}, {"_id": 0}).sort(
            [("sort_order", 1), ("created_at", -1)]
        ).to_list(500)
        cat = await _db.categories.find_one({"id": cat_id}, {"_id": 0})
        title = f"🔀 *Ordina Prodotti* — _{cat['name'] if cat else '?'}_"
    else:
        prods = await _db.products.find({}, {"_id": 0}).sort(
            [("sort_order", 1), ("created_at", -1)]
        ).to_list(500)
        title = "🔀 *Ordina Prodotti* — tutti"
    if not prods:
        await query.message.reply_text("📦 Nessun prodotto.", reply_markup=main_menu_keyboard())
        return
    rows = []
    for p in prods:
        name = p["name"][:24]
        rows.append([
            InlineKeyboardButton(f"📦 {name}", callback_data="noop"),
            InlineKeyboardButton("⬆️", callback_data=f"ordp_up_{p['id']}"),
            InlineKeyboardButton("⬇️", callback_data=f"ordp_dn_{p['id']}"),
        ])
    # Category filter row
    cats = await _db.categories.find({}, {"_id": 0}).to_list(100)
    cat_row = [InlineKeyboardButton("🌐 Tutti", callback_data="ordp_cat_all")]
    for c in cats[:8]:
        cat_row.append(InlineKeyboardButton(c["name"][:14], callback_data=f"ordp_cat_{c['id']}"))
    rows.append(cat_row[:4])
    if len(cat_row) > 4:
        rows.append(cat_row[4:8])
    rows.append([InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")])
    await query.message.reply_text(title, parse_mode=ParseMode.MARKDOWN,
                                   reply_markup=InlineKeyboardMarkup(rows))


async def order_products_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data.pop("order_cat_id", None)
    await _order_products_render(query, context)


async def order_products_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle ⬆️⬇️ arrows and category filter."""
    query = update.callback_query
    await query.answer()
    data = query.data
    if data == "ordp_cat_all":
        context.user_data.pop("order_cat_id", None)
        await _order_products_render(query, context)
        return
    if data.startswith("ordp_cat_"):
        context.user_data["order_cat_id"] = data.replace("ordp_cat_", "")
        await _order_products_render(query, context)
        return
    if data.startswith("ordp_up_") or data.startswith("ordp_dn_"):
        direction = -1 if data.startswith("ordp_up_") else 1
        pid = data.replace("ordp_up_", "").replace("ordp_dn_", "")
        cat_id = context.user_data.get("order_cat_id")
        filt = {"category_id": cat_id} if cat_id else {}
        # Reload current ordered list, normalize sort_order
        prods = await _db.products.find(filt, {"_id": 0, "id": 1, "sort_order": 1, "created_at": 1}).sort(
            [("sort_order", 1), ("created_at", -1)]
        ).to_list(500)
        # Assign canonical sort_order (1..N) to ensure consistency
        for idx, p in enumerate(prods):
            await _db.products.update_one({"id": p["id"]}, {"$set": {"sort_order": idx}})
            p["sort_order"] = idx
        # Find current position
        try:
            cur = next(i for i, p in enumerate(prods) if p["id"] == pid)
        except StopIteration:
            await query.message.reply_text("❌ Prodotto non trovato.", reply_markup=main_menu_keyboard())
            return
        new_pos = cur + direction
        if new_pos < 0 or new_pos >= len(prods):
            return  # already at boundary
        # Swap sort_order
        a, b = prods[cur], prods[new_pos]
        await _db.products.update_one({"id": a["id"]}, {"$set": {"sort_order": b["sort_order"]}})
        await _db.products.update_one({"id": b["id"]}, {"$set": {"sort_order": a["sort_order"]}})
        await _order_products_render(query, context)
        await _publish_after_change(query.message.chat_id, context)


# ─────────────────────── FAQ Panel ───────────────────────

def _faq_panel_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Aggiungi FAQ", callback_data="faq_add")],
        [InlineKeyboardButton("📋 Lista FAQ", callback_data="faq_list")],
        [InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")],
    ])


async def faq_panel_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    count = await _db.faqs.count_documents({})
    await query.edit_message_text(
        f"❓ *Pannello FAQ*\n\nFAQ attive: *{count}*\n\nLe FAQ vengono mostrate sul sito sotto il tasto *FAQ*.",
        parse_mode=ParseMode.MARKDOWN, reply_markup=_faq_panel_keyboard(),
    )


async def faq_list_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    faqs = await _db.faqs.find({}, {"_id": 0}).sort("sort_order", 1).to_list(500)
    if not faqs:
        await query.edit_message_text(
            "❓ Nessuna FAQ presente.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=_faq_panel_keyboard(),
        )
        return
    buttons = []
    for f in faqs:
        q = f.get("question", "?")[:32]
        buttons.append([
            InlineKeyboardButton(f"❓ {q}", callback_data="noop"),
            InlineKeyboardButton("⬆️", callback_data=f"faq_up_{f['id']}"),
            InlineKeyboardButton("⬇️", callback_data=f"faq_dn_{f['id']}"),
            InlineKeyboardButton("🗑️", callback_data=f"faq_del_{f['id']}"),
        ])
    buttons.append([InlineKeyboardButton("⬅️ Indietro", callback_data="faq_panel")])
    await query.edit_message_text("📋 *Lista FAQ*", parse_mode=ParseMode.MARKDOWN,
                                   reply_markup=InlineKeyboardMarkup(buttons))


async def faq_reorder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    direction = -1 if data.startswith("faq_up_") else 1
    fid = data.replace("faq_up_", "").replace("faq_dn_", "")
    faqs = await _db.faqs.find({}, {"_id": 0, "id": 1}).sort("sort_order", 1).to_list(500)
    for idx, f in enumerate(faqs):
        await _db.faqs.update_one({"id": f["id"]}, {"$set": {"sort_order": idx}})
    try:
        cur = next(i for i, f in enumerate(faqs) if f["id"] == fid)
    except StopIteration:
        return
    new_pos = cur + direction
    if new_pos < 0 or new_pos >= len(faqs):
        return
    a, b = faqs[cur], faqs[new_pos]
    await _db.faqs.update_one({"id": a["id"]}, {"$set": {"sort_order": new_pos}})
    await _db.faqs.update_one({"id": b["id"]}, {"$set": {"sort_order": cur}})
    await faq_list_show(update, context)
    await _publish_after_change(query.message.chat_id, context)


async def faq_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    fid = query.data.replace("faq_del_", "")
    await _db.faqs.delete_one({"id": fid})
    await query.message.reply_text("🗑️ FAQ eliminata.", reply_markup=_faq_panel_keyboard())
    await _publish_after_change(query.message.chat_id, context)


async def faq_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.message.reply_text(
        "➕ *Nuova FAQ*\n\nInvia la *domanda*:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return FAQ_Q


async def faq_add_question(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text:
        await update.message.reply_text("⚠️ Domanda vuota.", reply_markup=cancel_keyboard())
        return FAQ_Q
    context.user_data["faq_question"] = text
    await update.message.reply_text(
        "✍️ Ora invia la *risposta*:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return FAQ_A


async def faq_add_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    answer = (update.message.text or "").strip()
    question = context.user_data.get("faq_question")
    if not (question and answer):
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    # next sort_order = max + 1
    last = await _db.faqs.find({}, {"_id": 0, "sort_order": 1}).sort("sort_order", -1).to_list(1)
    next_so = (last[0]["sort_order"] + 1) if last and isinstance(last[0].get("sort_order"), int) else 0
    faq = {
        "id": str(uuid.uuid4()),
        "question": question,
        "answer": answer,
        "sort_order": next_so,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await _db.faqs.insert_one(faq)
    await update.message.reply_text(
        f"✅ FAQ aggiunta!\n\n*Q:* {question}\n*A:* {answer[:120]}",
        parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard(),
    )
    context.user_data.pop("faq_question", None)
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


# ─────────────────────── Pulsanti Home (label + visibilità) ───────────────────────

HOME_BUTTONS_DEFAULT = {
    "menu":  {"label": "Menù",            "visible": True, "order": 0},
    "links": {"label": "Link & contatti", "visible": True, "order": 1},
    "info":  {"label": "Info",            "visible": True, "order": 2},
    "faq":   {"label": "FAQ",             "visible": True, "order": 3},
}


async def _get_home_buttons():
    doc = await _db.system.find_one({"_id": "home_buttons"}, {"_id": 0}) or {}
    buttons = doc.get("buttons") or {}
    merged = {}
    for k, default in HOME_BUTTONS_DEFAULT.items():
        cur = buttons.get(k) or {}
        merged[k] = {
            "label": cur.get("label", default["label"]),
            "visible": cur.get("visible", default["visible"]),
            "order": cur.get("order", default["order"]),
        }
    return merged


async def _save_home_buttons(buttons):
    await _db.system.update_one(
        {"_id": "home_buttons"},
        {"$set": {"buttons": buttons, "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )


def _btn_panel_keyboard(buttons):
    rows = []
    for key in sorted(buttons.keys(), key=lambda k: buttons[k]["order"]):
        b = buttons[key]
        toggle = "🟢" if b["visible"] else "🔴"
        rows.append([
            InlineKeyboardButton(f"{toggle} {b['label']}", callback_data="noop"),
            InlineKeyboardButton("✏️ Rinomina", callback_data=f"btn_ren_{key}"),
            InlineKeyboardButton("👁️/🚫", callback_data=f"btn_tog_{key}"),
        ])
    rows.append([InlineKeyboardButton("⬅️ Indietro", callback_data="advanced_menu")])
    return InlineKeyboardMarkup(rows)


async def btn_panel_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    buttons = await _get_home_buttons()
    try:
        await query.edit_message_text(
            "🔘 *Pulsanti Home*\n\n"
            "Modifica il testo o nascondi i pulsanti della pagina splash.\n"
            "🟢 = visibile · 🔴 = nascosto",
            parse_mode=ParseMode.MARKDOWN, reply_markup=_btn_panel_keyboard(buttons),
        )
    except Exception:
        await query.message.reply_text(
            "🔘 *Pulsanti Home*",
            parse_mode=ParseMode.MARKDOWN, reply_markup=_btn_panel_keyboard(buttons),
        )


async def btn_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    key = query.data.replace("btn_tog_", "")
    buttons = await _get_home_buttons()
    if key not in buttons:
        return
    buttons[key]["visible"] = not buttons[key]["visible"]
    await _save_home_buttons(buttons)
    await _publish_after_change(query.message.chat_id, context)
    try:
        await query.edit_message_reply_markup(reply_markup=_btn_panel_keyboard(buttons))
    except Exception:
        pass


async def btn_rename_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    key = query.data.replace("btn_ren_", "")
    buttons = await _get_home_buttons()
    if key not in buttons:
        return ConversationHandler.END
    context.user_data["btn_rename_key"] = key
    await query.message.reply_text(
        f"✏️ Nuovo testo per il pulsante *{buttons[key]['label']}*:\n"
        "(max 30 caratteri)",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return BTN_RENAME


async def btn_rename_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    key = context.user_data.get("btn_rename_key")
    if not key:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    new_label = (update.message.text or "").strip()[:30]
    if not new_label:
        await update.message.reply_text("⚠️ Testo vuoto.", reply_markup=cancel_keyboard())
        return BTN_RENAME
    buttons = await _get_home_buttons()
    if key not in buttons:
        await update.message.reply_text("❌ Pulsante non trovato.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    buttons[key]["label"] = new_label
    await _save_home_buttons(buttons)
    await update.message.reply_text(
        f"✅ Pulsante aggiornato: *{new_label}*",
        parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard(),
    )
    context.user_data.pop("btn_rename_key", None)
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


# ---------------- Splash Badges (3 pills) ----------------
BADGE_DEFAULTS = [
    "2 anni di attività",
    "Spedizioni anonime e sicure ⚡",
    "Sempre 100% reship ✅",
]


async def _get_badges():
    doc = await _db.system.find_one({"_id": "splash_badges"}, {"_id": 0}) or {}
    badges = doc.get("badges") or []
    # Ensure exactly 3 slots
    out = []
    for i in range(3):
        out.append(badges[i] if i < len(badges) and badges[i] else BADGE_DEFAULTS[i])
    return out


async def _save_badges(badges):
    await _db.system.update_one(
        {"_id": "splash_badges"},
        {"$set": {"badges": badges, "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )


def _badge_panel_keyboard(badges):
    rows = []
    for i, txt in enumerate(badges):
        preview = (txt[:28] + "…") if len(txt) > 28 else txt
        rows.append([
            InlineKeyboardButton(f"{i+1}. {preview}", callback_data="noop"),
            InlineKeyboardButton("✏️ Modifica", callback_data=f"badge_edit_{i}"),
        ])
    rows.append([InlineKeyboardButton("↩️ Ripristina default", callback_data="badge_reset")])
    rows.append([InlineKeyboardButton("⬅️ Indietro", callback_data="advanced_menu")])
    return InlineKeyboardMarkup(rows)


async def badge_panel_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    badges = await _get_badges()
    text = (
        "🏷️ *Badge Splash*\n\n"
        "I 3 badge mostrati sotto il logo nella pagina di apertura.\n"
        "Tocca *Modifica* per cambiare il testo.\n\n"
        "Suggerimento: puoi usare emoji 🚀✅⚡"
    )
    try:
        await query.edit_message_text(
            text, parse_mode=ParseMode.MARKDOWN, reply_markup=_badge_panel_keyboard(badges),
        )
    except Exception:
        await query.message.reply_text(
            text, parse_mode=ParseMode.MARKDOWN, reply_markup=_badge_panel_keyboard(badges),
        )


async def badge_reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Ripristinati i testi di default")
    await _save_badges(list(BADGE_DEFAULTS))
    await _publish_after_change(query.message.chat_id, context)
    try:
        await query.edit_message_reply_markup(reply_markup=_badge_panel_keyboard(list(BADGE_DEFAULTS)))
    except Exception:
        pass


async def badge_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        idx = int(query.data.replace("badge_edit_", ""))
    except Exception:
        return ConversationHandler.END
    if idx < 0 or idx > 2:
        return ConversationHandler.END
    context.user_data["badge_edit_idx"] = idx
    badges = await _get_badges()
    await query.message.reply_text(
        f"✏️ Nuovo testo per il *badge {idx+1}* (attuale: _{badges[idx]}_)\n\n"
        "Max 40 caratteri. Inviami il nuovo testo:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return BADGE_EDIT


async def badge_edit_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    idx = context.user_data.get("badge_edit_idx")
    if idx is None:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    new_txt = (update.message.text or "").strip()[:40]
    if not new_txt:
        await update.message.reply_text("⚠️ Testo vuoto, riprova.", reply_markup=cancel_keyboard())
        return BADGE_EDIT
    badges = await _get_badges()
    badges[idx] = new_txt
    await _save_badges(badges)
    await update.message.reply_text(
        f"✅ Badge {idx+1} aggiornato: *{new_txt}*",
        parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard(),
    )
    context.user_data.pop("badge_edit_idx", None)
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def edit_product_desc_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    new_desc = (update.message.text or "").strip()
    res = await _db.products.update_one({"id": pid}, {"$set": {"description": new_desc}})
    if not res.matched_count:
        await update.message.reply_text("❌ Prodotto non trovato.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    await update.message.reply_text("✅ Descrizione aggiornata.", reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def edit_product_price_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pid = context.user_data.get("edit_prod_id")
    if not pid:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    unit = context.user_data.get("edit_prod_unit", "PZ")
    text = update.message.text or ""
    try:
        price, variants = _parse_price_input(text, unit)
    except ValueError as e:
        await update.message.reply_text(
            f"⚠️ {e}\n\nRiprova: un numero, o più righe `<taglia> <prezzo>`.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=cancel_keyboard(),
        )
        return EDIT_PROD_PRICE
    update_doc = {"price": price, "variants": variants or []}
    res = await _db.products.update_one({"id": pid}, {"$set": update_doc})
    if not res.matched_count:
        await update.message.reply_text("❌ Prodotto non trovato.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    if variants:
        lines = [f"✅ *Tagli aggiornati ({len(variants)}):*"]
        for v in variants:
            lines.append(f"• {v['label']} → €{v['price']:.2f}")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text(f"✅ Prezzo aggiornato: *€{price:.2f}/{unit}*",
                                        parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def delete_category_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    cats = await _db.categories.find({}, {"_id": 0}).to_list(100)
    if not cats:
        await query.edit_message_text("📁 Nessuna categoria.",
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))
        return ConversationHandler.END
    buttons = [[InlineKeyboardButton(f"🗑️ {c['name']}", callback_data=f"delc_{c['id']}")] for c in cats]
    buttons.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    await query.message.reply_text("🗑️ Quale categoria eliminare? (elimina anche i prodotti)",
                                    reply_markup=InlineKeyboardMarkup(buttons))
    return DEL_CATEGORY


async def delete_category_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    cid = query.data.replace("delc_", "")
    res = await _db.categories.delete_one({"id": cid})
    await _db.products.delete_many({"category_id": cid})
    text = "✅ Categoria e prodotti eliminati." if res.deleted_count else "❌ Categoria non trovata."
    await query.message.reply_text(text, reply_markup=main_menu_keyboard())
    if res.deleted_count:
        await _publish_after_change(query.message.chat_id, context)
    return ConversationHandler.END


# -------- Info Site Management --------
async def _get_info_doc():
    doc = await _db.system.find_one({"_id": "site_info"}, {"_id": 0}) or {}
    return {
        "title": doc.get("title", "Info"),
        "description": doc.get("description", ""),
        "links": doc.get("links", []),
    }


def info_panel_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Modifica testo", callback_data="info_edit_desc")],
        [InlineKeyboardButton("➕ Aggiungi link", callback_data="info_add_link")],
        [InlineKeyboardButton("📋 Lista link", callback_data="info_list_links")],
        [InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")],
    ])


def _html_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def info_panel_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    info = await _get_info_doc()
    raw_desc = info["description"] or ""
    desc_preview = raw_desc[:300]
    if raw_desc and len(raw_desc) > 300:
        desc_preview += "…"
    desc_html = _html_escape(desc_preview) if desc_preview else "<i>(nessun testo impostato)</i>"
    n_links = len(info["links"])
    text = (
        "ℹ️ <b>Pannello Info Sito</b>\n\n"
        f"📝 <b>Testo attuale:</b>\n{desc_html}\n\n"
        f"🔗 <b>Link:</b> {n_links}\n\n"
        "<i>I clienti vedranno questo contenuto cliccando su 'Info e Link' nel sito.</i>"
    )
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=info_panel_keyboard())
    except Exception as e:
        logger.warning("info_panel_show edit failed (%s) — falling back to plain text", e)
        await query.message.reply_text(
            f"ℹ️ Pannello Info Sito\n\nTesto attuale:\n{raw_desc or '(nessuno)'}\n\nLink: {n_links}",
            reply_markup=info_panel_keyboard(),
        )


async def info_edit_desc_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    info = await _get_info_doc()
    current = info["description"] or "(vuoto)"
    try:
        await query.message.reply_text(
            f"✏️ <b>Modifica testo info</b>\n\n<b>Attuale:</b>\n{_html_escape(current[:500])}\n\n"
            "Invia il <b>nuovo testo</b> (puoi usare più righe). "
            "Sarà visibile a chiunque visiti il sito.",
            parse_mode=ParseMode.HTML,
            reply_markup=cancel_keyboard(),
        )
    except Exception as e:
        logger.warning("info_edit_desc_start parse failed (%s) — plain", e)
        await query.message.reply_text(
            f"Modifica testo info\n\nAttuale:\n{current[:500]}\n\nInvia il nuovo testo:",
            reply_markup=cancel_keyboard(),
        )
    return INFO_DESC


async def info_edit_desc_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_text = update.message.text.strip()
    await _db.system.update_one(
        {"_id": "site_info"},
        {"$set": {"description": new_text}},
        upsert=True,
    )
    await update.message.reply_text("✅ Testo aggiornato.")
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def info_add_link_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    context.user_data.clear()
    await query.message.reply_text(
        "🔗 *Nuovo link*\n\nInvia l'*etichetta* (es. _Canale Telegram_, _Sito ufficiale_):",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=cancel_keyboard(),
    )
    return INFO_LINK_LABEL


async def info_add_link_label(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["link_label"] = update.message.text.strip()[:60]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📨 Telegram", callback_data="linksec_telegram"),
         InlineKeyboardButton("🔒 Signal", callback_data="linksec_signal")],
        [InlineKeyboardButton("✨ Altro", callback_data="linksec_other")],
        [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
    ])
    await update.message.reply_text(
        f"✅ Etichetta: *{context.user_data['link_label']}*\n\n"
        "In quale *sezione* va mostrato?",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb,
    )
    return INFO_LINK_SECTION


async def info_add_link_section(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    section_map = {
        "linksec_telegram": "telegram",
        "linksec_signal": "signal",
        "linksec_other": "other",
    }
    context.user_data["link_section"] = section_map.get(query.data, "other")
    await query.message.reply_text(
        "💬 *Sottotitolo* opzionale (es. _Bot & Canale_, _Diretto_, _Gruppo_) — "
        "oppure premi *Salta* per saltare.",
        parse_mode=ParseMode.MARKDOWN, reply_markup=skip_keyboard(),
    )
    return INFO_LINK_SUBTITLE


async def info_add_link_subtitle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["link_subtitle"] = update.message.text.strip()[:60]
    await update.message.reply_text(
        f"✅ Sottotitolo: *{context.user_data['link_subtitle']}*\n\n"
        "Ora invia l'*URL* (es. `https://t.me/iltuogruppo`):",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return INFO_LINK_URL


async def info_add_link_subtitle_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data["link_subtitle"] = ""
    await query.message.reply_text(
        "Ora invia l'*URL* (es. `https://t.me/iltuogruppo`):",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return INFO_LINK_URL


async def info_add_link_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    url = raw
    # Auto-normalize common shortcuts
    if url.startswith("@") and len(url) > 1:
        # Telegram username @username -> https://t.me/username
        url = f"https://t.me/{url[1:]}"
    elif url.startswith(("t.me/", "telegram.me/", "telegram.dog/")):
        url = f"https://{url}"
    elif url.startswith(("www.",)):
        url = f"https://{url}"
    # Accept any scheme://... or domain.tld/... shape
    is_full_url = url.startswith(("http://", "https://", "tg://", "ipfs://", "ipns://", "mailto:"))
    looks_like_domain = (not is_full_url) and ("." in url) and (" " not in url) and not url.startswith(".")
    if looks_like_domain:
        url = f"https://{url}"
        is_full_url = True
    if not is_full_url:
        await update.message.reply_text(
            "⚠️ URL non valido. Esempi accettati:\n"
            "• `https://esempio.com`\n"
            "• `t.me/iltuogruppo`\n"
            "• `@username`\n"
            "• `esempio.com`\n\nRiprova:",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=cancel_keyboard(),
        )
        return INFO_LINK_URL
    label = context.user_data.get("link_label", "Link")
    context.user_data["link_pending"] = {
        "id": str(uuid.uuid4()),
        "label": label,
        "url": url,
        "section": context.user_data.get("link_section", "other"),
        "subtitle": context.user_data.get("link_subtitle", ""),
    }
    await update.message.reply_text(
        f"✅ URL: `{url}`\n\n"
        "📸 Vuoi aggiungere un'*icona* personalizzata per questo link? "
        "Invia una foto (quadrata, max 1 MB), oppure premi *Salta* per usare l'icona automatica.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=skip_keyboard(),
    )
    return INFO_LINK_ICON


async def _finalize_link_save(update, context):
    pending = context.user_data.get("link_pending")
    if not pending:
        return ConversationHandler.END
    await _db.system.update_one(
        {"_id": "site_info"},
        {"$push": {"links": pending}},
        upsert=True,
    )
    label = pending.get("label", "Link")
    url = pending.get("url", "")
    icon_note = " (con icona)" if pending.get("icon_url") else ""
    context.user_data.clear()
    msg = update.message or update.callback_query.message
    await msg.reply_text(
        f"✅ Link aggiunto: *{label}*{icon_note} → {url}",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=main_menu_keyboard(),
    )
    await _publish_after_change(msg.chat_id, context)
    return ConversationHandler.END


async def info_add_link_icon_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receive icon photo for the new link, upload to IPFS, save."""
    pending = context.user_data.get("link_pending")
    if not pending:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    msg = update.message
    file = None
    if msg.photo:
        file = await msg.photo[-1].get_file()
        filename = f"link_icon_{pending['id']}.jpg"
        content_type = "image/jpeg"
    elif msg.document and (msg.document.mime_type or "").startswith("image/"):
        file = await msg.document.get_file()
        filename = msg.document.file_name or f"link_icon_{pending['id']}.jpg"
        content_type = msg.document.mime_type
    if not file:
        await msg.reply_text("⚠️ Non ho ricevuto un'immagine valida. Riprova o premi Salta.",
                             reply_markup=skip_keyboard())
        return INFO_LINK_ICON
    try:
        data = await file.download_as_bytearray()
        res = await upload_to_ipfs(bytes(data), filename, content_type)
        pending["icon_url"] = res.get("url") or f"https://gateway.pinata.cloud/ipfs/{res.get('cid', '')}"
        context.user_data["link_pending"] = pending
    except Exception as e:
        logger.warning("link icon upload failed: %s", e)
        await msg.reply_text("⚠️ Upload icona fallito, link salvato senza icona.")
    return await _finalize_link_save(update, context)


async def info_add_link_icon_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    return await _finalize_link_save(update, context)


async def info_list_links(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    info = await _get_info_doc()
    links = info["links"]
    if not links:
        await query.edit_message_text(
            "🔗 Nessun link presente.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="info_panel")]]),
        )
        return
    buttons = []
    total = len(links)
    for i, lk in enumerate(links):
        icon_mark = "🖼️" if lk.get("icon_url") else ""
        label = (lk['label'][:22] + "…") if len(lk['label']) > 22 else lk['label']
        buttons.append([
            InlineKeyboardButton(f"{icon_mark} {label}".strip(), callback_data=f"info_linkmng_{lk['id']}"),
        ])
        ctrl_row = []
        if i > 0:
            ctrl_row.append(InlineKeyboardButton("⬆️", callback_data=f"info_linkmv_up_{lk['id']}"))
        else:
            ctrl_row.append(InlineKeyboardButton("•", callback_data="noop"))
        if i < total - 1:
            ctrl_row.append(InlineKeyboardButton("⬇️", callback_data=f"info_linkmv_dn_{lk['id']}"))
        else:
            ctrl_row.append(InlineKeyboardButton("•", callback_data="noop"))
        ctrl_row.append(InlineKeyboardButton("🗑️ Elimina", callback_data=f"info_dellink_{lk['id']}"))
        buttons.append(ctrl_row)
    buttons.append([InlineKeyboardButton("⬅️ Indietro", callback_data="info_panel")])
    try:
        await query.edit_message_text(
            "🔗 <b>Gestione link</b>\n\nTocca un link per modificarlo · ⬆️⬇️ per riordinare · 🗑️ per eliminare.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning("info_list_links edit failed (%s) — sending plain", e)
        await query.message.reply_text(
            "Gestione link",
            reply_markup=InlineKeyboardMarkup(buttons),
            disable_web_page_preview=True,
        )


def _link_manage_keyboard(link):
    icon_label = "🖼️ Cambia icona" if link.get("icon_url") else "🖼️ Aggiungi icona"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📝 Modifica etichetta", callback_data=f"info_linkedlbl_{link['id']}")],
        [InlineKeyboardButton("🔗 Modifica URL", callback_data=f"info_linkedurl_{link['id']}")],
        [InlineKeyboardButton(icon_label, callback_data=f"info_linkico_{link['id']}")],
        [InlineKeyboardButton("🗑️ Elimina", callback_data=f"info_dellink_{link['id']}")],
        [InlineKeyboardButton("⬅️ Indietro", callback_data="info_list_links")],
    ])


async def info_link_manage(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    link_id = query.data.replace("info_linkmng_", "")
    info = await _get_info_doc()
    link = next((lk for lk in info["links"] if lk["id"] == link_id), None)
    if not link:
        await query.message.reply_text("❌ Link non trovato.", reply_markup=main_menu_keyboard())
        return
    icon_state = "✅ icona personalizzata" if link.get("icon_url") else "automatica"
    text = (
        f"🔗 <b>{_html_escape(link['label'])}</b>\n"
        f"   {_html_escape(link.get('url',''))}\n"
        f"   Icona: {icon_state}"
    )
    try:
        await query.edit_message_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=_link_manage_keyboard(link),
            disable_web_page_preview=True,
        )
    except Exception:
        await query.message.reply_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=_link_manage_keyboard(link),
            disable_web_page_preview=True,
        )


async def info_link_move(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    data = query.data  # info_linkmv_up_<id> or info_linkmv_dn_<id>
    direction = "up" if "_up_" in data else "dn"
    link_id = data.split("_", 3)[-1]
    info = await _get_info_doc()
    links = info["links"]
    idx = next((i for i, lk in enumerate(links) if lk["id"] == link_id), -1)
    if idx == -1:
        return
    target = idx - 1 if direction == "up" else idx + 1
    if target < 0 or target >= len(links):
        return
    links[idx], links[target] = links[target], links[idx]
    await _db.system.update_one({"_id": "site_info"}, {"$set": {"links": links}}, upsert=True)
    await _publish_after_change(query.message.chat_id, context)
    # refresh the list
    await info_list_links(update, context)


async def info_link_edit_label_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    link_id = query.data.replace("info_linkedlbl_", "")
    context.user_data["edit_link_id"] = link_id
    await query.message.reply_text(
        "📝 Inviami la *nuova etichetta* per questo link (max 40 caratteri):",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return INFO_LINK_EDIT_LABEL


async def info_link_edit_label_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    link_id = context.user_data.pop("edit_link_id", None)
    if not link_id:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    new_label = (update.message.text or "").strip()[:40]
    if not new_label:
        await update.message.reply_text("⚠️ Etichetta vuota, riprova.", reply_markup=cancel_keyboard())
        context.user_data["edit_link_id"] = link_id
        return INFO_LINK_EDIT_LABEL
    await _db.system.update_one(
        {"_id": "site_info", "links.id": link_id},
        {"$set": {"links.$.label": new_label}},
    )
    await update.message.reply_text(f"✅ Etichetta aggiornata: *{new_label}*",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def info_link_edit_url_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    link_id = query.data.replace("info_linkedurl_", "")
    context.user_data["edit_link_id"] = link_id
    await query.message.reply_text(
        "🔗 Inviami il *nuovo URL* (es. https://t.me/handle):",
        parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
    )
    return INFO_LINK_EDIT_URL


async def info_link_edit_url_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    link_id = context.user_data.pop("edit_link_id", None)
    if not link_id:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    new_url = (update.message.text or "").strip()
    if not new_url or " " in new_url or "." not in new_url:
        await update.message.reply_text("⚠️ URL non valido, riprova.", reply_markup=cancel_keyboard())
        context.user_data["edit_link_id"] = link_id
        return INFO_LINK_EDIT_URL
    if not new_url.startswith("http"):
        new_url = "https://" + new_url
    await _db.system.update_one(
        {"_id": "site_info", "links.id": link_id},
        {"$set": {"links.$.url": new_url}},
    )
    await update.message.reply_text(f"✅ URL aggiornato: `{new_url}`",
                                    parse_mode=ParseMode.MARKDOWN, reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    return ConversationHandler.END


async def info_delete_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    link_id = query.data.replace("info_dellink_", "")
    await _db.system.update_one(
        {"_id": "site_info"},
        {"$pull": {"links": {"id": link_id}}},
    )
    await query.message.reply_text("🗑️ Link eliminato.", reply_markup=main_menu_keyboard())
    await _publish_after_change(query.message.chat_id, context)


async def info_link_icon_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start changing icon for an existing link."""
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    link_id = query.data.replace("info_linkico_", "")
    info = await _get_info_doc()
    link = next((lk for lk in info["links"] if lk["id"] == link_id), None)
    if not link:
        await query.message.reply_text("❌ Link non trovato.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    context.user_data["edit_link_id"] = link_id
    has_icon = bool(link.get("icon_url"))
    kb_rows = []
    if has_icon:
        kb_rows.append([InlineKeyboardButton("🗑️ Rimuovi icona", callback_data="link_ico_remove")])
    kb_rows.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    await query.message.reply_text(
        f"🖼️ *Icona link: {link['label']}*\n\n"
        f"Stato attuale: {'icona personalizzata ✅' if has_icon else 'icona automatica'}\n\n"
        "Invia una *foto* per impostarla come icona (quadrata, max 1 MB).",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(kb_rows),
    )
    return INFO_LINK_EDIT_ICON


async def info_link_icon_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Icona rimossa")
    link_id = context.user_data.pop("edit_link_id", None)
    if not link_id:
        return ConversationHandler.END
    await _db.system.update_one(
        {"_id": "site_info", "links.id": link_id},
        {"$unset": {"links.$.icon_url": ""}},
    )
    await query.message.reply_text("🗑️ Icona personalizzata rimossa.", reply_markup=main_menu_keyboard())
    await _publish_after_change(query.message.chat_id, context)
    return ConversationHandler.END


async def info_link_icon_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    link_id = context.user_data.get("edit_link_id")
    if not link_id:
        await update.message.reply_text("❌ Sessione scaduta.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    msg = update.message
    file = None
    if msg.photo:
        file = await msg.photo[-1].get_file()
        filename = f"link_icon_{link_id}.jpg"
        content_type = "image/jpeg"
    elif msg.document and (msg.document.mime_type or "").startswith("image/"):
        file = await msg.document.get_file()
        filename = msg.document.file_name or f"link_icon_{link_id}.jpg"
        content_type = msg.document.mime_type
    if not file:
        await msg.reply_text("⚠️ Foto non valida, riprova.")
        return INFO_LINK_EDIT_ICON
    try:
        data = await file.download_as_bytearray()
        res = await upload_to_ipfs(bytes(data), filename, content_type)
        url = res.get("url") or f"https://gateway.pinata.cloud/ipfs/{res.get('cid', '')}"
    except Exception as e:
        logger.warning("link icon upload failed: %s", e)
        await msg.reply_text("⚠️ Upload fallito, riprova.")
        return INFO_LINK_EDIT_ICON
    await _db.system.update_one(
        {"_id": "site_info", "links.id": link_id},
        {"$set": {"links.$.icon_url": url}},
    )
    context.user_data.pop("edit_link_id", None)
    await msg.reply_text("✅ Icona aggiornata.", reply_markup=main_menu_keyboard())
    await _publish_after_change(msg.chat_id, context)
    return ConversationHandler.END


# -------- Cancel --------
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text("❌ Operazione annullata.", reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text("❌ Operazione annullata.", reply_markup=main_menu_keyboard())
    return ConversationHandler.END


# ---------------- Notifications (kept for backward compat / orders) ----------------
async def notify_admins_new_order(order: dict):
    """Deprecated: orders are now sent directly by users via Telegram deep link."""
    return


# ---------------- Backup / Restore ----------------
async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.message.reply_text("⛔ Accesso negato.")
        return
    await update.message.reply_text("⏳ Preparo il backup...")
    try:
        cats = await _db.categories.find({}, {"_id": 0}).to_list(10000)
        prods = await _db.products.find({}, {"_id": 0}).to_list(10000)
        state = await _db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
        backup = {
            "version": 1,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "ipfs_state": state,
            "categories": cats,
            "products": prods,
        }
        import json as _json
        payload = _json.dumps(backup, ensure_ascii=False, indent=2).encode("utf-8")
        from io import BytesIO
        bio = BytesIO(payload)
        bio.name = f"ilveropinko-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        await context.bot.send_document(
            chat_id=user.id, document=bio, filename=bio.name,
            caption=f"💾 Backup completo\n📦 {len(cats)} categorie · {len(prods)} prodotti\n"
                    f"🔑 IPNS: `{state.get('ipns_name', '?')[:24]}…`\n\n"
                    "Inviami questo file con didascalia */restore* per ripristinare in un nuovo deploy.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as e:
        logger.exception("backup failed")
        await update.message.reply_text(f"❌ Errore backup: {e}")


async def cmd_restore_doc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receive a backup JSON file with caption '/restore' and rebuild DB."""
    user = update.effective_user
    if not is_admin(user.id):
        return
    msg = update.message
    if not msg.document:
        return
    caption = (msg.caption or "").strip().lower()
    if not caption.startswith("/restore"):
        return
    await msg.reply_text("⏳ Carico backup e ripristino...")
    try:
        f = await msg.document.get_file()
        data = await f.download_as_bytearray()
        import json as _json
        backup = _json.loads(bytes(data).decode("utf-8"))
        cats = backup.get("categories", [])
        prods = backup.get("products", [])
        await _db.categories.delete_many({})
        await _db.products.delete_many({})
        if cats:
            await _db.categories.insert_many(cats)
        if prods:
            await _db.products.insert_many(prods)
        await msg.reply_text(f"✅ Ripristinato: {len(cats)} categorie · {len(prods)} prodotti")
        await _publish_after_change(user.id, context)
    except Exception as e:
        logger.exception("restore failed")
        await msg.reply_text(f"❌ Errore restore: {e}")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        return
    state = await _db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
    text = (
        "📡 *Stato IPFS / IPNS*\n\n"
        f"🔑 IPNS Name:\n`{state.get('ipns_name', 'non ancora pubblicato')}`\n\n"
        f"📦 Ultimo CID catalogo:\n`{state.get('cid', '—')}`\n\n"
        f"⏰ Aggiornato: {state.get('updated_at', '—')}\n\n"
        "🌐 Gateway:\n"
        f"`https://ipfs.io/ipns/{state.get('ipns_name', '')}`\n\n"
        "🔧 Per ENS contenthash usa:\n"
        f"`ipns://{state.get('ipns_name', '')}`"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_republish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        return
    await update.message.reply_text("⏳ Ripubblico il catalogo su IPFS+IPNS...")
    await _publish_after_change(user.id, context)


# -------- Edit Category (rename + change photo) --------
async def edit_category_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return ConversationHandler.END
    cats = await _db.categories.find({}, {"_id": 0}).to_list(100)
    if not cats:
        await query.edit_message_text("📁 Nessuna categoria da modificare.",
                                       reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Indietro", callback_data="back_main")]]))
        return ConversationHandler.END
    buttons = [[InlineKeyboardButton(f"✏️ {c['name']}", callback_data=f"editc_{c['id']}")] for c in cats]
    buttons.append([InlineKeyboardButton("❌ Annulla", callback_data="cancel")])
    await query.message.reply_text("✏️ Quale categoria vuoi modificare?",
                                    reply_markup=InlineKeyboardMarkup(buttons))
    return EDIT_CAT_SELECT


async def edit_category_select(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    cid = query.data.replace("editc_", "")
    cat = await _db.categories.find_one({"id": cid}, {"_id": 0})
    if not cat:
        await query.edit_message_text("❌ Categoria non trovata.")
        return ConversationHandler.END
    context.user_data["edit_cat_id"] = cid
    context.user_data["edit_cat_name"] = cat["name"]
    buttons = [
        [InlineKeyboardButton("📝 Cambia Nome", callback_data="edit_field_name")],
        [InlineKeyboardButton("🖼️ Cambia Foto", callback_data="edit_field_photo")],
        [InlineKeyboardButton("🗑️ Rimuovi Foto", callback_data="edit_field_remove_photo")],
        [InlineKeyboardButton("❌ Annulla", callback_data="cancel")],
    ]
    text = f"✏️ Modifica *{cat['name']}*\n\nCosa vuoi cambiare?"
    if cat.get("image_url"):
        text += f"\n\n🖼️ Foto attuale: già impostata"
    else:
        text += "\n\n🖼️ Foto attuale: predefinita"
    await query.message.reply_text(text, parse_mode=ParseMode.MARKDOWN,
                                    reply_markup=InlineKeyboardMarkup(buttons))
    return EDIT_CAT_FIELD


async def edit_category_field(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    field = query.data
    if field == "edit_field_name":
        await query.message.reply_text(
            f"📝 Nuovo nome per *{context.user_data['edit_cat_name']}*:",
            parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
        )
        return EDIT_CAT_NAME
    elif field == "edit_field_photo":
        await query.message.reply_text(
            f"🖼️ Invia la nuova foto per *{context.user_data['edit_cat_name']}*:",
            parse_mode=ParseMode.MARKDOWN, reply_markup=cancel_keyboard(),
        )
        return EDIT_CAT_PHOTO
    elif field == "edit_field_remove_photo":
        cid = context.user_data["edit_cat_id"]
        await _db.categories.update_one({"id": cid}, {"$set": {"image_url": None, "image_cid": None}})
        await query.message.reply_text("✅ Foto rimossa (verrà usata quella predefinita).",
                                        reply_markup=main_menu_keyboard())
        await _publish_after_change(query.from_user.id, context)
        context.user_data.clear()
        return ConversationHandler.END
    return EDIT_CAT_FIELD


async def edit_category_name_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_name = update.message.text.strip()
    cid = context.user_data["edit_cat_id"]
    new_slug = new_name.lower().replace(" ", "-")
    await _db.categories.update_one(
        {"id": cid}, {"$set": {"name": new_name, "slug": new_slug}}
    )
    # Also update category_name on all products of this category
    await _db.products.update_many({"category_id": cid}, {"$set": {"category_name": new_name}})
    await update.message.reply_text(f"✅ Categoria rinominata in *{new_name}*", parse_mode=ParseMode.MARKDOWN,
                                     reply_markup=main_menu_keyboard())
    await _publish_after_change(update.message.chat_id, context)
    context.user_data.clear()
    return ConversationHandler.END


async def edit_category_photo_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    await msg.reply_text("⏳ Carico la foto su IPFS...")
    try:
        if msg.photo:
            file_obj = await msg.photo[-1].get_file()
            ext, content_type = "jpg", "image/jpeg"
        elif msg.document and msg.document.mime_type and msg.document.mime_type.startswith("image/"):
            file_obj = await msg.document.get_file()
            content_type = msg.document.mime_type
            ext = content_type.split("/")[-1]
        else:
            await msg.reply_text("⚠️ Invia un'immagine valida.")
            return EDIT_CAT_PHOTO
        data = await file_obj.download_as_bytearray()
        filename = f"{uuid.uuid4().hex}.{ext}"
        result = await upload_to_ipfs(bytes(data), filename, content_type)
        cid = context.user_data["edit_cat_id"]
        await _db.categories.update_one(
            {"id": cid},
            {"$set": {"image_url": result["url"], "image_cid": result["cid"]}},
        )
        await msg.reply_text(f"✅ Foto aggiornata!\n`{result['cid']}`", parse_mode=ParseMode.MARKDOWN,
                              reply_markup=main_menu_keyboard())
        await _publish_after_change(msg.chat_id, context)
        context.user_data.clear()
        return ConversationHandler.END
    except Exception as e:
        logger.exception("edit category photo failed")
        await msg.reply_text(f"❌ Errore: {e}", reply_markup=main_menu_keyboard())
        return ConversationHandler.END


# ---------------- Daily backup + IPNS key export/import ----------------
async def cmd_backup_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Force run an auto-backup right now."""
    user = update.effective_user
    if not is_admin(user.id):
        return
    await update.message.reply_text("⏳ Eseguo backup automatico su IPFS...")
    result = await run_daily_backup(_db, _application, list(ADMIN_IDS))
    if not result.get("ok"):
        await update.message.reply_text(f"❌ Errore: {result.get('error')}")


async def cmd_export_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Export the IPNS private key and send it as a file. SECRET!"""
    user = update.effective_user
    if not is_admin(user.id):
        return
    if update.message.chat.type != "private":
        await update.message.reply_text("⛔ Per sicurezza, esegui questo comando solo in chat privata.")
        return
    await update.message.reply_text(
        "🔐 Esporto la chiave IPNS...\n"
        "⚠️ *Chiunque possegga questo file può ripubblicare al tuo posto.* Conservalo offline.",
        parse_mode=ParseMode.MARKDOWN,
    )
    try:
        key_bytes = await export_ipns_key()
        from io import BytesIO
        bio = BytesIO(key_bytes)
        bio.name = f"ipns-key-{datetime.now().strftime('%Y%m%d-%H%M%S')}.key"
        await context.bot.send_document(
            chat_id=user.id,
            document=bio,
            filename=bio.name,
            caption=(
                "🔑 *Chiave IPNS esportata*\n\n"
                "📌 Per *ripristinare su un altro server*:\n"
                "1. Installa kubo e questo backend\n"
                "2. Inviami questo file con didascalia */import_key*\n"
                "3. Il nuovo server pubblicherà allo *stesso IPNS* — ENS continua a funzionare\n\n"
                "🛡️ *Conservala come la chiave di casa.* "
                "Salvala su una USB criptata o in un password manager."
            ),
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as e:
        logger.exception("export_key failed")
        await update.message.reply_text(f"❌ Errore: {e}")


async def cmd_import_key_doc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receive a .key file with caption '/import_key' and import it as the IPNS key."""
    user = update.effective_user
    if not is_admin(user.id):
        return
    msg = update.message
    if not msg.document:
        return
    caption = (msg.caption or "").strip().lower()
    if not caption.startswith("/import_key"):
        return
    if msg.chat.type != "private":
        await msg.reply_text("⛔ Solo in chat privata.")
        return
    await msg.reply_text("⏳ Importo la chiave IPNS...")
    try:
        f = await msg.document.get_file()
        data = await f.download_as_bytearray()
        new_name = await import_ipns_key(bytes(data), replace=True)
        await msg.reply_text(
            f"✅ Chiave importata.\nIPNS name:\n`{new_name}`\n\n"
            "⚠️ Riavvia il backend o usa `/republish` per pubblicare il primo aggiornamento.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as e:
        logger.exception("import_key failed")
        await msg.reply_text(f"❌ Errore: {e}")


# ---------------- Persistent shortcut bar dispatcher ----------------
async def shortcut_dispatch(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle taps on the persistent ReplyKeyboard at the bottom."""
    user = update.effective_user
    if not is_admin(user.id):
        return
    text = (update.message.text or "").strip()

    if text == SHORTCUT_LABELS["menu"]:
        await update.message.reply_text(
            "🍝 *Pannello Admin*\n\nScegli un'azione:",
            reply_markup=main_menu_keyboard(),
            parse_mode=ParseMode.MARKDOWN,
        )
    elif text == SHORTCUT_LABELS["add_product"]:
        # Show the inline "Add Product" entry — user taps it to start the conversation
        await update.message.reply_text(
            "Tocca per iniziare:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("➕ Aggiungi Prodotto", callback_data="add_product")]]),
        )
    elif text == SHORTCUT_LABELS["list_products"]:
        products = await _db.products.find({}, {"_id": 0}).sort("created_at", -1).to_list(50)
        if not products:
            await update.message.reply_text("📦 Nessun prodotto presente.")
            return
        lines = ["📦 *Lista Prodotti*\n"]
        for p in products:
            stock = "✅" if p.get("in_stock", True) else "❌"
            lines.append(f"{stock} *{p['name']}* — €{p['price']:.2f}/{p['unit']}\n  _{p.get('category_name','')}_")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    elif text == SHORTCUT_LABELS["status"]:
        state = await _db.system.find_one({"_id": "ipfs_state"}, {"_id": 0}) or {}
        msg = (
            "📡 *Stato IPFS / IPNS*\n\n"
            f"🔑 IPNS: `{state.get('ipns_name', 'n/a')[:24]}…`\n"
            f"📦 CID: `{state.get('cid', '—')[:24]}…`\n"
            f"⏰ {state.get('updated_at', '—')}\n"
        )
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    elif text == SHORTCUT_LABELS["backup"]:
        await cmd_backup(update, context)
    elif text == SHORTCUT_LABELS["republish"]:
        await update.message.reply_text("⏳ Ripubblico su IPFS+IPNS...")
        await _publish_after_change(user.id, context)


# ---------------- Application Setup ----------------
def build_application() -> Application:
    app_builder = Application.builder().token(BOT_TOKEN)
    application = app_builder.build()

    # Product conversation
    product_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_product_start, pattern="^add_product$")],
        states={
            PROD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, prod_name)],
            PROD_CATEGORY: [CallbackQueryHandler(prod_category, pattern="^cat_")],
            PROD_SUBCATEGORY: [CallbackQueryHandler(prod_subcategory, pattern="^psub_")],
            PROD_UNIT: [CallbackQueryHandler(prod_unit, pattern="^unit_")],
            PROD_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, prod_price)],
            PROD_DESCRIPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, prod_description_text),
                CallbackQueryHandler(prod_description_skip, pattern="^skip$"),
            ],
            PROD_PHOTO: [
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, prod_photo),
                CallbackQueryHandler(prod_photo_skip, pattern="^skip$"),
            ],
            PROD_VIDEO: [
                MessageHandler(filters.VIDEO | filters.Document.VIDEO, prod_video),
                CallbackQueryHandler(prod_video_skip, pattern="^skip$"),
            ],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    # Category conversation
    category_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_category_start, pattern="^add_category$")],
        states={
            CAT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, cat_name)],
            CAT_DESCRIPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, cat_description),
                CallbackQueryHandler(cat_description_skip, pattern="^skip$"),
            ],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    # Delete conversations
    delete_prod_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(delete_product_start, pattern="^delete_product$")],
        states={DEL_PRODUCT: [CallbackQueryHandler(delete_product_confirm, pattern="^delp_")]},
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    edit_prod_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(edit_product_start, pattern="^edit_product$")],
        states={
            EDIT_PROD_SELECT: [CallbackQueryHandler(edit_product_select, pattern="^editp_")],
            EDIT_PROD_FIELD: [CallbackQueryHandler(edit_product_field, pattern="^(editpf_|badgep_)")],
            EDIT_PROD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_product_name_save)],
            EDIT_PROD_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_product_desc_save)],
            EDIT_PROD_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_product_price_save)],
            EDIT_PROD_PHOTO: [
                CallbackQueryHandler(edit_product_field, pattern="^editpf_photo_del$"),
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, edit_product_photo_save),
            ],
            EDIT_PROD_VIDEO: [
                CallbackQueryHandler(edit_product_field, pattern="^editpf_video_del$"),
                MessageHandler(filters.VIDEO | filters.Document.VIDEO, edit_product_video_save),
            ],
            EDIT_PROD_CATEGORY: [CallbackQueryHandler(edit_product_category_save, pattern="^editpc_")],
            EDIT_PROD_SUBCATEGORY: [CallbackQueryHandler(edit_product_subcategory_save, pattern="^editps_")],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )
    delete_cat_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(delete_category_start, pattern="^delete_category$")],
        states={DEL_CATEGORY: [CallbackQueryHandler(delete_category_confirm, pattern="^delc_")]},
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    edit_cat_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(edit_category_start, pattern="^edit_category$")],
        states={
            EDIT_CAT_SELECT: [CallbackQueryHandler(edit_category_select, pattern="^editc_")],
            EDIT_CAT_FIELD: [CallbackQueryHandler(edit_category_field, pattern="^edit_field_")],
            EDIT_CAT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_category_name_save)],
            EDIT_CAT_PHOTO: [MessageHandler(filters.PHOTO | filters.Document.IMAGE, edit_category_photo_save)],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    info_edit_desc_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(info_edit_desc_start, pattern="^info_edit_desc$")],
        states={
            INFO_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, info_edit_desc_save)],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    info_add_link_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(info_add_link_start, pattern="^info_add_link$")],
        states={
            INFO_LINK_LABEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, info_add_link_label)],
            INFO_LINK_SECTION: [CallbackQueryHandler(info_add_link_section, pattern="^linksec_")],
            INFO_LINK_SUBTITLE: [
                CallbackQueryHandler(info_add_link_subtitle_skip, pattern="^skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, info_add_link_subtitle_text),
            ],
            INFO_LINK_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, info_add_link_url)],
            INFO_LINK_ICON: [
                CallbackQueryHandler(info_add_link_icon_skip, pattern="^skip$"),
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, info_add_link_icon_photo),
            ],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    info_link_icon_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(info_link_icon_start, pattern="^info_linkico_")],
        states={
            INFO_LINK_EDIT_ICON: [
                CallbackQueryHandler(info_link_icon_remove, pattern="^link_ico_remove$"),
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, info_link_icon_photo),
            ],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    sub_add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(sub_add_start, pattern="^sub_add$")],
        states={SUB_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, sub_add_save)]},
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    sub_rename_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(sub_rename_start, pattern="^sub_rn_")],
        states={SUB_RENAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, sub_rename_save)]},
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("menu", start))
    application.add_handler(CommandHandler("backup", cmd_backup))
    application.add_handler(CommandHandler("backup_now", cmd_backup_now))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("republish", cmd_republish))
    application.add_handler(CommandHandler("export_key", cmd_export_key))
    application.add_handler(MessageHandler(filters.Document.ALL & filters.CaptionRegex(r"^/restore"), cmd_restore_doc))
    application.add_handler(MessageHandler(filters.Document.ALL & filters.CaptionRegex(r"^/import_key"), cmd_import_key_doc))
    application.add_handler(product_conv)
    application.add_handler(category_conv)
    application.add_handler(delete_prod_conv)
    application.add_handler(edit_prod_conv)
    application.add_handler(delete_cat_conv)
    application.add_handler(edit_cat_conv)
    application.add_handler(info_edit_desc_conv)
    application.add_handler(info_add_link_conv)
    application.add_handler(info_link_icon_conv)
    application.add_handler(sub_add_conv)
    application.add_handler(sub_rename_conv)
    application.add_handler(CallbackQueryHandler(sub_panel_show, pattern="^sub_panel$"))
    application.add_handler(CallbackQueryHandler(sub_list_for_category, pattern="^sub_for_"))
    application.add_handler(CallbackQueryHandler(sub_delete, pattern="^sub_del_"))
    application.add_handler(CallbackQueryHandler(sub_move_up, pattern="^sub_up_"))
    application.add_handler(CallbackQueryHandler(sub_move_down, pattern="^sub_dn_"))
    application.add_handler(CallbackQueryHandler(info_panel_show, pattern="^info_panel$"))
    application.add_handler(CallbackQueryHandler(info_list_links, pattern="^info_list_links$"))
    application.add_handler(CallbackQueryHandler(info_link_manage, pattern="^info_linkmng_"))
    application.add_handler(CallbackQueryHandler(info_link_move, pattern="^info_linkmv_(up|dn)_"))
    application.add_handler(CallbackQueryHandler(info_delete_link, pattern="^info_dellink_"))

    info_link_label_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(info_link_edit_label_start, pattern="^info_linkedlbl_")],
        states={INFO_LINK_EDIT_LABEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, info_link_edit_label_save)]},
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False, allow_reentry=True,
    )
    info_link_url_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(info_link_edit_url_start, pattern="^info_linkedurl_")],
        states={INFO_LINK_EDIT_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, info_link_edit_url_save)]},
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False, allow_reentry=True,
    )
    application.add_handler(info_link_label_conv)
    application.add_handler(info_link_url_conv)

    # Ordina Prodotti
    application.add_handler(CallbackQueryHandler(order_products_start, pattern="^order_products$"))
    application.add_handler(CallbackQueryHandler(order_products_handler, pattern="^ordp_"))

    # Badge Splash (3 pills sotto il logo)
    badge_edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(badge_edit_start, pattern="^badge_edit_\\d+$")],
        states={
            BADGE_EDIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, badge_edit_save)],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"), CommandHandler("cancel", cancel), CommandHandler("start", cancel)],
        per_message=False,
        allow_reentry=True,
    )
    application.add_handler(badge_edit_conv)
    application.add_handler(CallbackQueryHandler(badge_panel_show, pattern="^badge_panel$"))
    application.add_handler(CallbackQueryHandler(badge_reset, pattern="^badge_reset$"))

    # Search text handler runs at group=-1 (higher priority than the generic
    # MessageHandlers below) but only acts when user_data['awaiting_search'] is set.
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, search_text_handler),
        group=-1,
    )
    application.add_handler(CallbackQueryHandler(menu_callback))
    return application


async def _do_publish_and_notify(application, chat_id: int):
    """Background worker: publish to IPFS+IPNS and notify the admin when done."""
    if not _publish_fn:
        return
    try:
        result = await _publish_fn()
    except Exception as e:
        logger.exception("publish failed: %s", e)
        if chat_id:
            try:
                await application.bot.send_message(
                    chat_id=chat_id,
                    text=f"⚠️ Aggiornamento IPFS fallito: {e}",
                    reply_markup=main_menu_keyboard(),
                )
            except Exception:
                pass
        return
    if not (chat_id and result):
        return
    cid = result.get("cid", "?")
    ipns = result.get("ipns_name", "")
    text = (
        "🌐 *Sito aggiornato su IPFS*\n"
        f"📦 CID: `{cid[:16]}…`\n"
        f"🔗 IPNS: `{ipns[:16]}…`\n"
        "_I clienti vedono già le modifiche._"
    )
    try:
        await application.bot.send_message(
            chat_id=chat_id, text=text,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=main_menu_keyboard(),
        )
    except Exception:
        logger.exception("notify after publish failed")


# Debounce: coalesce rapid catalog changes into ONE publish after 3s of calm.
# This prevents the bot from being slowed down by N concurrent Pinata+IPNS
# pipelines when the admin makes several rapid edits.
_publish_debounce_task: asyncio.Task | None = None
_publish_debounce_chat: int | None = None


async def _debounced_publish_worker(application, delay: float):
    global _publish_debounce_task, _publish_debounce_chat
    try:
        await asyncio.sleep(delay)
        chat_id = _publish_debounce_chat
        _publish_debounce_task = None
        _publish_debounce_chat = None
        await _do_publish_and_notify(application, chat_id)
    except asyncio.CancelledError:
        # A newer change came in — that task will take over
        pass


async def _publish_after_change(chat_id: int = None, context=None):
    """Schedule an IPFS+IPNS republish — debounced (3s) so rapid edits coalesce.

    Returns IMMEDIATELY. The actual publish runs in the background after the
    admin has stopped making changes for 3 seconds. The admin receives one
    consolidated notification when publishing completes.
    """
    global _publish_debounce_task, _publish_debounce_chat
    if not _publish_fn or _application is None:
        return
    # Cancel previously scheduled publish — only the latest one runs
    if _publish_debounce_task and not _publish_debounce_task.done():
        _publish_debounce_task.cancel()
    _publish_debounce_chat = chat_id
    _publish_debounce_task = asyncio.create_task(
        _debounced_publish_worker(_application, 3.0)
    )



async def start_bot(db, publish_fn=None):
    """Start the bot with long polling as a background task."""
    global _db, _application, _publish_fn, _scheduler
    _db = db
    _publish_fn = publish_fn
    if not BOT_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN not set; bot will not start.")
        return
    # Auto-disable bot on dev/preview hosts to avoid Telegram polling conflicts
    # with the production deployment. Preview uses a local MongoDB; production
    # uses an Emergent-managed Mongo URL that does NOT contain "localhost".
    mongo_url = os.environ.get("MONGO_URL", "")
    if "localhost" in mongo_url or "127.0.0.1" in mongo_url:
        logger.warning("Bot disabled on preview host (local MongoDB detected).")
        return
    _application = build_application()
    await _application.initialize()
    await _application.start()
    await _application.updater.start_polling(drop_pending_updates=True)
    logger.info("Telegram bot polling started")

    # Daily auto-backup at 03:00 UTC
    try:
        _scheduler = AsyncIOScheduler(timezone="UTC")
        _scheduler.add_job(
            run_daily_backup,
            CronTrigger(hour=3, minute=0),
            args=[_db, _application, list(ADMIN_IDS)],
            id="daily_backup",
            replace_existing=True,
        )
        _scheduler.start()
        logger.info("Daily auto-backup scheduled at 03:00 UTC")
    except Exception as e:
        logger.exception("scheduler setup failed: %s", e)

    try:
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        logger.info("Bot task cancelled")
        raise


async def stop_bot():
    global _application, _scheduler
    if _scheduler:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            pass
        _scheduler = None
    if _application is None:
        return
    try:
        if _application.updater and _application.updater.running:
            await _application.updater.stop()
        if _application.running:
            await _application.stop()
        await _application.shutdown()
    except Exception:
        logger.exception("Error stopping bot")
    _application = None
