# telegram_forward_bot.py
# Requires: python-telegram-bot v20+  (pip install "python-telegram-bot==20.*")
# Python 3.10+

import json
import logging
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

# ================== CONFIG ==================
BOT_TOKEN = "8424964636:AAErJSsV144pGrOiFN1Un1UlURCdmZbN2nM"

# set the two target chat IDs (use negative numbers for (super)groups)
GROUP_X_ID = -4930971918  # ← غيّرها
GROUP_Y_ID = -4888488735  # ← غيّرها

# Mode options:
# "pinned"  -> ينسخ فقط الردود على الرسالة المُثبّتة في كل مجموعة
# "hashtag" -> ينسخ فقط الرسائل/الردود التي تحتوي الهاشتاغ المحدد
MODE = "pinned"  # أو "hashtag"
TRIGGER_HASHTAG = "#send"  # مستخدم فقط إذا MODE == "hashtag"

# ملف التخزين الدائم للخرائط
DATA_FILE = Path("message_map.json")

# تسجيل
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("tg-bridge")
# ============================================

"""
هيكلية التخزين داخل message_map.json:
{
  "forward_map": { "<src_chat>:<src_msg_id>": {"dst_chat": <id>, "dst_msg_id": <id>} , ... },
  "reverse_map": { "<dst_chat>:<dst_msg_id>": {"src_chat": <id>, "src_msg_id": <id>} , ... }
}
"""
data: Dict[str, Dict[str, Dict[str, int]]] = {"forward_map": {}, "reverse_map": {}}


# ---------- أدوات تخزين ----------
def load_data() -> None:
    global data
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            if "forward_map" not in data or "reverse_map" not in data:
                raise ValueError("Corrupt data file")
            logger.info("Loaded %d forward mappings.", len(data.get("forward_map", {})))
        except Exception as e:
            logger.error("Failed to load data file: %s. Reinitializing.", e)
            data = {"forward_map": {}, "reverse_map": {}}
            save_data()
    else:
        save_data()


def save_data() -> None:
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def mk_key(chat_id: int, msg_id: int) -> str:
    return f"{chat_id}:{msg_id}"


def get_mapping_from_src(chat_id: int, msg_id: int) -> Optional[Tuple[int, int]]:
    """لو عندنا رسالة أصلية في (chat_id,msg_id) رجّع (dst_chat, dst_msg_id) إن وُجدت"""
    entry = data["forward_map"].get(mk_key(chat_id, msg_id))
    if entry:
        return int(entry["dst_chat"]), int(entry["dst_msg_id"])
    return None


def get_mapping_from_dst(chat_id: int, msg_id: int) -> Optional[Tuple[int, int]]:
    """لو عندنا رسالة منسوخة في (chat_id,msg_id) رجّع أصلها (src_chat, src_msg_id) إن وُجدت"""
    entry = data["reverse_map"].get(mk_key(chat_id, msg_id))
    if entry:
        return int(entry["src_chat"]), int(entry["src_msg_id"])
    return None


def put_mapping(src_chat: int, src_msg_id: int, dst_chat: int, dst_msg_id: int) -> None:
    data["forward_map"][mk_key(src_chat, src_msg_id)] = {"dst_chat": dst_chat, "dst_msg_id": dst_msg_id}
    data["reverse_map"][mk_key(dst_chat, dst_msg_id)] = {"src_chat": src_chat, "src_msg_id": src_msg_id}
    save_data()


# ---------- منطق المزامنة ----------
async def fetch_pinned_id(chat: Chat, context: ContextTypes.DEFAULT_TYPE) -> Optional[int]:
    """
    أحياناً pinned_message مش مرفقة داخل Update. نجيبها صراحة عبر get_chat.
    """
    try:
        if chat.pinned_message:
            return chat.pinned_message.message_id
        full = await context.bot.get_chat(chat.id)
        if full and full.pinned_message:
            return full.pinned_message.message_id
    except Exception as e:
        logger.warning("Could not fetch pinned message for chat %s: %s", chat.id, e)
    return None


def has_hashtag(msg: Message, tag: str) -> bool:
    if not tag:
        return False
    txt = msg.text or msg.caption or ""
    return tag in txt


async def should_process_message(msg: Message, chat: Chat, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    نقرر هل هذه الرسالة مؤهلة للنسخ حسب وضع التشغيل.
    - دائماً لازم تكون Reply (حسب المطلوب).
    - في وضع pinned: لازم يكون الرد تجاه الرسالة المثبتة في هذا الشات.
    - في وضع hashtag: يكفي وجود الهاشتاغ في النص/الكابشن.
    """
    if not msg.reply_to_message:
        return False

    if MODE == "pinned":
        pinned_id = await fetch_pinned_id(chat, context)
        if not pinned_id:
            return False
        return msg.reply_to_message.message_id == pinned_id

    if MODE == "hashtag":
        return has_hashtag(msg, TRIGGER_HASHTAG)

    return False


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
    await update.message.reply_text("بوت الربط شغّال ✅\n/use /id لمعرفة chat_id.\n/current_mode لعرض الإعدادات.")


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    await update.message.reply_text(f"chat_id: {chat.id}")


async def current_mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"MODE = {MODE}\n"
        f"Hashtag = {TRIGGER_HASHTAG}\n"
        f"Group X = {GROUP_X_ID}\n"
        f"Group Y = {GROUP_Y_ID}\n"
        f"Mappings: {len(data['forward_map'])} pairs"
    )


# ---------- المعالج الرئيسي للرسائل ----------
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg: Message = update.effective_message
    if not msg:
        return

    # تجاهل رسائل البوت (مهم لمنع اللوبات)
    if msg.from_user and msg.from_user.is_bot:
        return

    chat = update.effective_chat
    chat_id = chat.id

    # نتعامل فقط داخل المجموعتين المحددتين
    if chat_id not in (GROUP_X_ID, GROUP_Y_ID):
        return

    # لازم تكون Reply أصلاً
    if not msg.reply_to_message:
        return

    other_chat_id = GROUP_Y_ID if chat_id == GROUP_X_ID else GROUP_X_ID

    # هل هذه الرسالة هي رد على رسالة سبق وتم نسخها (أي الرد على النسخة)؟
    # إذا نعم، نرجّع الرد إلى الأصل بناءً على reverse_map
    replied = msg.reply_to_message
    rev = get_mapping_from_dst(chat_id, replied.message_id)
    if rev:
        src_chat, src_msg_id = rev
        copied = await copy_to_chat(context, msg, src_chat, reply_to_message_id=src_msg_id)
        if copied:
            # نسجّل مسار جديد لهذه الرسالة نفسها كي نكمل السلسلة بالاتجاهين
            put_mapping(chat_id, msg.message_id, src_chat, copied.message_id)
        return

    # أو: هل هذه الرسالة رد على أصل سبق نسخُه إلى الجهة الأخرى؟
    fwd = get_mapping_from_src(chat_id, replied.message_id)
    if fwd:
        dst_chat, dst_msg_id = fwd
        copied = await copy_to_chat(context, msg, dst_chat, reply_to_message_id=dst_msg_id)
        if copied:
            put_mapping(chat_id, msg.message_id, dst_chat, copied.message_id)
        return

    # إذا لم تكن ضمن سلسلة قائمة، نتحقق من شرط التشغيل (pinned / hashtag)
    if not await should_process_message(msg, chat, context):
        return

    # هذه أول رسالة تُطلق سلسلة جديدة: ننسخها إلى المجموعة المقابلة كرسالة مستقلة
    copied = await copy_to_chat(context, msg, other_chat_id, reply_to_message_id=None)
    if copied:
        # نخزن الربط بالاتجاهين
        put_mapping(chat_id, msg.message_id, other_chat_id, copied.message_id)


# ---------- التشغيل ----------
def main():
    load_data()
    if BOT_TOKEN == "PUT_YOUR_BOT_TOKEN_HERE":
        raise SystemExit("⚠️ ضع توكن البوت في BOT_TOKEN قبل التشغيل.")

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("current_mode", current_mode_cmd))

    # نعالج كل الرسائل العادية (نص، ميديا... كـ Message)
    app.add_handler(MessageHandler(filters.ALL & ~filters.StatusUpdate.ALL, handle_message))

    logger.info("Bot is up. Bridging %s <-> %s in mode=%s", GROUP_X_ID, GROUP_Y_ID, MODE)
    app.run_polling(close_loop=False)


if __name__ == "__main__":
    main()
