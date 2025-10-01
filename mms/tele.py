# telegram_forward_bot.py
# Requires: python-telegram-bot >=22.4,<23   (pip install "python-telegram-bot>=22.4,<23" "httpx[http2]" aiolimiter)
# Python 3.10+

import json
import logging
import os
import sys
import asyncio
from pathlib import Path
from typing import Dict, Optional, Tuple

from telegram import Update, Message, Chat
from telegram.error import Forbidden, BadRequest
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    MessageHandler,
    CommandHandler,
    filters,
)

# ------------- ويندوز: إصلاح حدثي للـ event loop -------------
if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# ================== CONFIG ==================
# ضَع القيم عبر متغيّرات بيئة (أفضل) أو بدّل القيم الافتراضية هنا
BOT_TOKEN = os.getenv("BOT_TOKEN", "8424964636:AAErJSsV144pGrOiFN1Un1UlURCdmZbN2nM")

# استخدم أرقام المجموعتين (سالب عادةً للسوبرجروب). تستطيع وضعها بمتغيّرات بيئة أيضًا.
GROUP_X_ID = int(os.getenv("GROUP_X_ID", "-4888488735"))  # ← غيّرها
GROUP_Y_ID = int(os.getenv("GROUP_Y_ID", "-4930971918"))  # ← غيّرها

# هاشتاغ التشغيل الافتراضي (تقدر تغيّره لاحقًا بأمر /set_tag)
DEFAULT_TRIGGER_HASHTAG = os.getenv("TRIGGER_HASHTAG", "#send")

# ملف التخزين الدائم للخرائط والإعدادات
DATA_FILE = Path("message_map.json")

# تسجيل
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("tg-bridge-hashtag")
# ============================================

"""
هيكلية التخزين داخل message_map.json:
{
  "forward_map": { "<src_chat>:<src_msg_id>": {"dst_chat": <id>, "dst_msg_id": <id>} , ... },
  "reverse_map": { "<dst_chat>:<dst_msg_id>": {"src_chat": <id>, "src_msg_id": <id>} , ... },
  "config": {"trigger_hashtag": "#send"}
}
"""
data: Dict[str, Dict] = {"forward_map": {}, "reverse_map": {}, "config": {"trigger_hashtag": DEFAULT_TRIGGER_HASHTAG}}


# ---------- أدوات تخزين ----------
def load_data() -> None:
    global data
    if DATA_FILE.exists():
        try:
            raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            # تأمين مفاتيح أساسية
            raw.setdefault("forward_map", {})
            raw.setdefault("reverse_map", {})
            raw.setdefault("config", {})
            raw["config"].setdefault("trigger_hashtag", DEFAULT_TRIGGER_HASHTAG)
            data = raw
            logger.info(
                "Loaded mappings: %d pairs | hashtag=%s",
                len(data["forward_map"]),
                data["config"]["trigger_hashtag"],
            )
        except Exception as e:
            logger.error("Failed to load data file: %s. Reinitializing.", e)
            data = {"forward_map": {}, "reverse_map": {}, "config": {"trigger_hashtag": DEFAULT_TRIGGER_HASHTAG}}
            save_data()
    else:
        save_data()


def save_data() -> None:
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def mk_key(chat_id: int, msg_id: int) -> str:
    return f"{chat_id}:{msg_id}"


def get_mapping_from_src(chat_id: int, msg_id: int) -> Optional[Tuple[int, int]]:
    entry = data["forward_map"].get(mk_key(chat_id, msg_id))
    if entry:
        return int(entry["dst_chat"]), int(entry["dst_msg_id"])
    return None


def get_mapping_from_dst(chat_id: int, msg_id: int) -> Optional[Tuple[int, int]]:
    entry = data["reverse_map"].get(mk_key(chat_id, msg_id))
    if entry:
        return int(entry["src_chat"]), int(entry["src_msg_id"])
    return None


def put_mapping(src_chat: int, src_msg_id: int, dst_chat: int, dst_msg_id: int) -> None:
    data["forward_map"][mk_key(src_chat, src_msg_id)] = {"dst_chat": dst_chat, "dst_msg_id": dst_msg_id}
    data["reverse_map"][mk_key(dst_chat, dst_msg_id)] = {"src_chat": src_chat, "src_msg_id": src_msg_id}
    save_data()


def get_hashtag() -> str:
    return str(data.get("config", {}).get("trigger_hashtag", DEFAULT_TRIGGER_HASHTAG))


def set_hashtag(new_tag: str) -> str:
    if "config" not in data:
        data["config"] = {}
    data["config"]["trigger_hashtag"] = new_tag
    save_data()
    return new_tag


# ---------- منطق المطابقة والنسخ ----------
def has_hashtag(msg: Message, tag: str) -> bool:
    if not tag:
        return False
    txt = (msg.text or msg.caption or "")
    return tag.lower() in txt.lower()


async def copy_to_chat(
    context: ContextTypes.DEFAULT_TYPE,
    src_msg: Message,
    dst_chat_id: int,
    reply_to_message_id: Optional[int] = None,
) -> Optional[Message]:
    try:
        copied = await context.bot.copy_message(
            chat_id=dst_chat_id,
            from_chat_id=src_msg.chat_id,
            message_id=src_msg.message_id,
            reply_to_message_id=reply_to_message_id,
            allow_sending_without_reply=True,
            protect_content=False,
        )
        return copied
    except Forbidden as e:
        logger.error("Forbidden when copying to %s: %s", dst_chat_id, e)
    except BadRequest as e:
        logger.error("BadRequest when copying to %s: %s", dst_chat_id, e)
    except Exception as e:
        logger.exception("Unexpected error copying to %s: %s", dst_chat_id, e)
    return None


# ---------- الأوامر ----------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "بوت الربط (هاشتاغ مود) شغّال ✅\n"
        "الأوامر: /id, /status, /set_tag #وسم"
    )


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    await update.message.reply_text(f"chat_id: {chat.id}")


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Mode: hashtag-only\n"
        f"Hashtag: {get_hashtag()}\n"
        f"Group X: {GROUP_X_ID}\n"
        f"Group Y: {GROUP_Y_ID}\n"
        f"Mappings: {len(data['forward_map'])} pairs"
    )


async def set_tag_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("استخدم: /set_tag #وسم")
    tag = " ".join(context.args).strip()
    if not tag.startswith("#"):
        return await update.message.reply_text("الوسم يجب أن يبدأ بـ # مثل: #send")
    new_tag = set_hashtag(tag)
    await update.message.reply_text(f"تم ضبط الهاشتاغ إلى: {new_tag}")


# ---------- المعالج الرئيسي ----------
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg: Message = update.effective_message
    if not msg:
        return

    # منع اللوبات: تجاهل رسائل البوتات (ومن ضمنها رسائل البوت نفسه)
    if msg.from_user and msg.from_user.is_bot:
        return

    chat_id = update.effective_chat.id
    if chat_id not in (GROUP_X_ID, GROUP_Y_ID):
        return

    # لازم تكون Reply أصلاً (حسب مواصفتك)
    if not msg.reply_to_message:
        return

    other_chat_id = GROUP_Y_ID if chat_id == GROUP_X_ID else GROUP_X_ID
    replied = msg.reply_to_message

    # 1) رد على "نسخة" سابقة؟ (لدينا reverse_map) → ارجعه للأصل
    rev = get_mapping_from_dst(chat_id, replied.message_id)
    if rev:
        src_chat, src_msg_id = rev
        copied = await copy_to_chat(context, msg, src_chat, reply_to_message_id=src_msg_id)
        if copied:
            put_mapping(chat_id, msg.message_id, src_chat, copied.message_id)
        return

    # 2) رد على "أصل" سبق نسخه؟ (لدينا forward_map) → ارسله للنسخة
    fwd = get_mapping_from_src(chat_id, replied.message_id)
    if fwd:
        dst_chat, dst_msg_id = fwd
        copied = await copy_to_chat(context, msg, dst_chat, reply_to_message_id=dst_msg_id)
        if copied:
            put_mapping(chat_id, msg.message_id, dst_chat, copied.message_id)
        return

    # 3) إن لم تكن ضمن سلسلة قائمة: نتحقق من شرط الهاشتاغ
    tag = get_hashtag()
    if not has_hashtag(msg, tag):
        return

    # أول رسالة تطلق سلسلة جديدة: ننسخها للطرف الآخر كرسالة مستقلة
    copied = await copy_to_chat(context, msg, other_chat_id, reply_to_message_id=None)
    if copied:
        put_mapping(chat_id, msg.message_id, other_chat_id, copied.message_id)


# ---------- التشغيل ----------
def main():
    load_data()

    if not BOT_TOKEN or BOT_TOKEN == "PUT_BOT_TOKEN_HERE":
        raise SystemExit("⚠️ ضع BOT_TOKEN كمتغيّر بيئة أو داخل الكود مؤقتًا للتجربة.")

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("set_tag", set_tag_cmd))

    # نعالج كل الرسائل (نص/ميديا) باستثناء تحديثات الحالة
    app.add_handler(MessageHandler(filters.ALL & ~filters.StatusUpdate.ALL, handle_message))

    logger.info("Bot is up. Hashtag=%s | Bridge %s <-> %s", get_hashtag(), GROUP_X_ID, GROUP_Y_ID)
    app.run_polling(close_loop=False)


if __name__ == "__main__":
    main()
