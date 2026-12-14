import asyncio
import binascii
import json
import logging
import re
import time
import requests
from Crypto.Cipher import AES
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.error import TimedOut
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

# ==========================================
# কনফিগারেশন (সব এক ফাইলেই দেওয়া আছে)
# ==========================================
BOT_TOKEN = "9153056531:AAHFEz__XjDMlhT-pBrPmn8i0cpQekVi7og"
API_BASE_URL = "https://astroinfotools.42web.io/fflikeapi/api.php"
CHANNEL_USERNAME = "@ty_shakib_1"
CHANNEL_URL = "https://t.me/ty_shakib_1"
DEFAULT_SERVER = "BD"
COOLDOWN_SECONDS = 0
API_TIMEOUT_SECONDS = 20.0
# ==========================================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

cooldowns: dict[int, float] = {}
waiting_for_uid: set[int] = set()
verified_users: set[int] = set()


def escape_md(text: object) -> str:
    s = str(text)
    for ch in ("_", "*", "`", "["):
        s = s.replace(ch, f"\\{ch}")
    return s


def solve_slowaes_cookie(html_text: str) -> tuple[str, str] | None:
    """
    42web.io / InfinityFree slowAES চ্যালেঞ্জ থেকে কুকি নাম ও hex ভ্যালু বের করে।
    """
    try:
        a_match = re.search(r'a\s*=\s*toNumbers\("([0-9a-fA-F]+)"\)', html_text)
        b_match = re.search(r'b\s*=\s*toNumbers\("([0-9a-fA-F]+)"\)', html_text)
        c_match = re.search(r'c\s*=\s*toNumbers\("([0-9a-fA-F]+)"\)', html_text)
        cookie_match = re.search(r'document\.cookie\s*=\s*"([^=]+)="', html_text)

        if not (a_match and b_match and c_match):
            return None

        key = binascii.unhexlify(a_match.group(1))
        iv = binascii.unhexlify(b_match.group(1))
        ct = binascii.unhexlify(c_match.group(1))

        cipher = AES.new(key, AES.MODE_CBC, iv)
        decrypted = cipher.decrypt(ct)
        cookie_val = binascii.hexlify(decrypted).decode("utf-8").lower()
        cookie_name = cookie_match.group(1).strip() if cookie_match else "__test"
        return cookie_name, cookie_val
    except Exception as e:
        logging.warning("slowAES solve failed: %s", e)
        return None


async def is_channel_member(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int | None,
    force_check: bool = False,
) -> bool:
    if not user_id:
        return False

    if not force_check and user_id in verified_users:
        return True

    try:
        member = await context.bot.get_chat_member(
            chat_id=CHANNEL_USERNAME, user_id=user_id
        )
        status = getattr(member, "status", "")
        is_joined = status in ("creator", "administrator", "member", "restricted")
        if is_joined:
            verified_users.add(user_id)
        else:
            verified_users.discard(user_id)
        return is_joined
    except Exception as e:
        logging.warning("Channel check error: %s", e)
        return False


async def send_verify_box(update: Update) -> None:
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📢 Join Channel", url=CHANNEL_URL)],
            [InlineKeyboardButton("✅ Verify Join", callback_data="verify_join")],
        ]
    )
    text = (
        "🔒 *Channel Verification*\n\n"
        "ফ্রিতে লাইক নিতে আগে চ্যানেলে জয়েন করুন:\n"
        f"👉 *{escape_md(CHANNEL_USERNAME)}*\n\n"
        "চ্যানেলে জয়েন করার পর নিচের *Verify Join* বাটনে চাপ দিন।"
    )
    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.reply_text(
            text, parse_mode="Markdown", reply_markup=kb
        )
    elif update.message:
        await update.message.reply_text(text, parse_mode="Markdown", reply_markup=kb)


def get_main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton("/start"), KeyboardButton("❤️ Free Like")]],
        resize_keyboard=True,
    )


async def show_main_menu(update: Update, first_name: str = "Player") -> None:
    text = (
        "⚡ *FREE FIRE LIKE BOT* ⚡\n\n"
        f"স্বাগতম, *{escape_md(first_name)}*! 🔥\n"
        "ভেরিফিকেশন সম্পন্ন হয়েছে। নিচের *❤️ Free Like* বাটনে চাপ দিয়ে অথবা সরাসরি *UID* পাঠিয়ে ফ্রিতে লাইক নাও।"
    )
    target = update.callback_query.message if update.callback_query else update.message
    if target:
        await target.reply_text(
            text, parse_mode="Markdown", reply_markup=get_main_menu()
        )


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def fetch_like_sync(uid: str, server: str) -> tuple[str, dict | None]:
    session = requests.Session()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Connection": "keep-alive",
    }

    last_text = ""
    params = {"uid": uid, "server_name": server}

    for attempt in range(3):
        resp = session.get(
            API_BASE_URL,
            params=params,
            headers=headers,
            timeout=API_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        last_text = resp.text or ""

        json_data = _extract_json(last_text)
        if isinstance(json_data, dict):
            return last_text, json_data

        if "slowAES" in last_text or "document.cookie" in last_text:
            solved = solve_slowaes_cookie(last_text)
            if solved:
                c_name, c_val = solved
                session.cookies.set(
                    c_name, c_val, domain="astroinfotools.42web.io", path="/"
                )
            params = {"uid": uid, "server_name": server, "i": "1"}
            time.sleep(0.8)
            continue

        break

    return last_text, _extract_json(last_text)


def format_like_result(
    uid: str, server: str, raw_text: str, json_data: dict | None
) -> str:
    if isinstance(json_data, dict):
        nickname = str(json_data.get("PlayerNickname") or "Player")
        api_uid = str(json_data.get("UID") or uid)
        likes_before = json_data.get("LikesbeforeCommand")
        likes_after = json_data.get("LikesafterCommand")
        likes_given = json_data.get("LikesGivenByAPI")
        status_code = json_data.get("Status")

        sent_count = 0
        try:
            if likes_given is not None:
                sent_count = int(likes_given)
            elif likes_before is not None and likes_after is not None:
                sent_count = max(0, int(likes_after) - int(likes_before))
        except (ValueError, TypeError):
            sent_count = 0

        if sent_count > 0 or status_code == 1:
            out = "✅ *FREE LIKE SENT SUCCESSFULLY*\n━━━━━━━━━━━━━━━\n"
            out += f"👤 *NAME* ➜ *{escape_md(nickname)}*\n"
            out += f"🆔 *UID* ➜ `{escape_md(api_uid)}`\n"
            out += f"🌍 *SERVER* ➜ *{server}*\n"
            out += f"❤️ *LIKES SENT* ➜ *+{sent_count}*\n"
            if likes_before is not None:
                out += f"👍 *LIKES BEFORE* ➜ *{escape_md(likes_before)}*\n"
            if likes_after is not None:
                out += f"💚 *LIKES AFTER* ➜ *{escape_md(likes_after)}*\n"
            out += "━━━━━━━━━━━━━━━\n⚡ *TY SHAKIB* ⚡"
            return out

        out = "⚠️ *LIKE LIMIT / ALREADY RECEIVED*\n━━━━━━━━━━━━━━━\n"
        out += f"👤 *NAME* ➜ *{escape_md(nickname)}*\n"
        out += f"🆔 *UID* ➜ `{escape_md(api_uid)}`\n"
        out += f"🌍 *SERVER* ➜ *{server}*\n"
        out += f"❤️ *LIKES SENT* ➜ *{escape_md(likes_given if likes_given is not None else 0)}*\n"
        if likes_before is not None:
            out += f"👍 *LIKES BEFORE* ➜ *{escape_md(likes_before)}*\n"
        if likes_after is not None:
            out += f"💚 *LIKES AFTER* ➜ *{escape_md(likes_after)}*\n"
        out += "📌 *NOTE* ➜ *আজকের লাইক লিমিট পূর্ণ বা আগে লাইক নেওয়া হয়েছে*\n"
        out += "━━━━━━━━━━━━━━━\n⚡ *TY SHAKIB* ⚡"
        return out

    # কোনো JS/HTML চ্যালেঞ্জ বা অ-JSON রেসপন্স এলে raw কোড না দেখিয়ে পরিষ্কার বার্তা
    return (
        "⚠️ *API SERVER BUSY / BLOCKED*\n━━━━━━━━━━━━━━━\n"
        f"🆔 *UID* ➜ `{uid}`\n"
        f"🌍 *SERVER* ➜ *{server}*\n"
        "📌 *NOTE* ➜ *API হোস্টিং সাময়িক ব্লক/চ্যালেঞ্জ দিচ্ছে, একটু পর আবার চেষ্টা করুন*\n"
        "━━━━━━━━━━━━━━━\n⚡ *TY SHAKIB* ⚡"
    )


async def send_free_like(
    update: Update, context: ContextTypes.DEFAULT_TYPE, uid: str, server: str
) -> None:
    user = update.effective_user
    user_id = user.id if user else None
    clean_server = (server or DEFAULT_SERVER).upper()

    msg_obj = update.callback_query.message if update.callback_query else update.message
    if not msg_obj:
        return

    if not re.fullmatch(r"\d{6,15}", uid):
        await msg_obj.reply_text(
            "❌ *সঠিক UID দিন!*\nউদাহরণ: `3079555020` বা `3079555020 BD`",
            parse_mode="Markdown",
        )
        return

    if user_id and COOLDOWN_SECONDS > 0:
        now = time.time()
        last = cooldowns.get(user_id, 0.0)
        if (now - last) < COOLDOWN_SECONDS:
            rem = int(COOLDOWN_SECONDS - (now - last)) + 1
            await msg_obj.reply_text(
                f"⏳ অনুগ্রহ করে *{rem} সেকেন্ড* অপেক্ষা করুন।",
                parse_mode="Markdown",
            )
            return
        cooldowns[user_id] = now

    wait_msg = await msg_obj.reply_text(
        f"⚡ *লাইক পাঠানো হচ্ছে...*\n\n🆔 UID: `{uid}`\n🌍 Server: `{clean_server}`",
        parse_mode="Markdown",
    )

    try:
        raw_text, json_data = await asyncio.to_thread(
            fetch_like_sync, uid, clean_server
        )
        formatted = format_like_result(uid, clean_server, raw_text, json_data)
        again_kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "🔁 Again Free Like",
                        callback_data=f"again_like:{uid}:{clean_server}",
                    )
                ]
            ]
        )
        await wait_msg.edit_text(
            formatted, parse_mode="Markdown", reply_markup=again_kb
        )

    except Exception as e:
        logging.warning("send_free_like error: %s", e)
        retry_kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "🔄 Retry", callback_data=f"again_like:{uid}:{clean_server}"
                    )
                ]
            ]
        )
        await wait_msg.edit_text(
            f"❌ *লাইক পাঠানো যায়নি!*\n\n🆔 UID: `{uid}`\n🌍 Server: `{clean_server}`\n📝 কারণ: API সার্ভার রেসপন্স করেনি বা কানেকশন আটকেছে।",
            parse_mode="Markdown",
            reply_markup=retry_kb,
        )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    joined = await is_channel_member(
        context, user.id if user else None, force_check=True
    )
    if not joined:
        await send_verify_box(update)
        return
    await show_main_menu(update, user.first_name if user else "Player")


async def like_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    joined = await is_channel_member(context, user.id if user else None)
    if not joined:
        await send_verify_box(update)
        return

    args = context.args or []
    if not args:
        if update.message:
            await update.message.reply_text(
                "⚠️ দয়া করে UID দিন।\nউদাহরণ: `/like 3079555020 BD`",
                parse_mode="Markdown",
            )
        return

    uid = args[0]
    server = args[1] if len(args) > 1 else DEFAULT_SERVER
    await send_free_like(update, context, uid, server)


async def callback_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    if not query:
        return

    user = update.effective_user
    user_id = user.id if user else None
    data = query.data or ""

    if data == "verify_join":
        joined = await is_channel_member(context, user_id, force_check=True)
        if not joined:
            await query.answer(
                "❌ আগে চ্যানেলে জয়েন করুন, তারপর Verify Join-এ চাপ দিন!",
                show_alert=True,
            )
            return
        await query.answer("✅ Verified!")
        if query.message:
            try:
                await query.message.edit_text(
                    "✅ *ভেরিফিকেশন সম্পন্ন হয়েছে!*", parse_mode="Markdown"
                )
            except Exception:
                pass
        await show_main_menu(update, user.first_name if user else "Player")
        return

    match = re.fullmatch(r"again_like:(\d{6,15}):([A-Z0-9]+)", data, re.IGNORECASE)
    if match:
        joined = await is_channel_member(context, user_id)
        if not joined:
            await query.answer("Join channel first!", show_alert=True)
            await send_verify_box(update)
            return
        await query.answer("Sending likes...")
        await send_free_like(update, context, match.group(1), match.group(2))


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    user = update.effective_user
    user_id = user.id if user else None

    if text == "/start":
        await start_cmd(update, context)
        return

    if text.startswith("/"):
        return

    joined = await is_channel_member(context, user_id)
    if not joined:
        await send_verify_box(update)
        return

    if text == "❤️ Free Like":
        if user_id:
            waiting_for_uid.add(user_id)
        await update.message.reply_text(
            "❤️ *Free Like*\n\nতোমার Free Fire *UID* পাঠাও (চাইলে শেষে সার্ভারও দিতে পারো):\nযেমন: `3079555020` বা `3079555020 BD`",
            parse_mode="Markdown",
        )
        return

    if user_id and user_id in waiting_for_uid:
        waiting_for_uid.remove(user_id)
        parts = text.split()
        uid = parts[0]
        server = parts[1] if len(parts) > 1 else DEFAULT_SERVER
        await send_free_like(update, context, uid, server)
        return

    parts = text.split()
    if parts and re.fullmatch(r"\d{6,15}", parts[0]):
        uid = parts[0]
        server = parts[1] if len(parts) > 1 else DEFAULT_SERVER
        await send_free_like(update, context, uid, server)


async def error_handler(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    if isinstance(context.error, TimedOut):
        logging.warning("Telegram API TimedOut (retrying)...")
        return
    logging.error("Unhandled error: %s", context.error)


async def post_init(application) -> None:
    try:
        await application.bot.set_my_commands([BotCommand("start", "বট শুরু করুন")])
    except Exception as e:
        logging.warning("Could not set bot commands: %s", e)


def build_app():
    request = HTTPXRequest(
        connect_timeout=20.0,
        read_timeout=20.0,
        write_timeout=20.0,
        pool_timeout=20.0,
    )
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .request(request)
        .get_updates_request(request)
        .post_init(post_init)
        .build()
    )
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("like", like_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT, text_handler))
    app.add_error_handler(error_handler)
    return app


def main() -> None:
    while True:
        try:
            app = build_app()
            print("🚀 Free Like Bot is running in Termux...")
            app.run_polling(drop_pending_updates=True, timeout=20)
            break
        except TimedOut:
            print("⚠️ Telegram connection TimedOut. Retrying in 3 seconds...")
            time.sleep(3)
        except Exception as e:
            print(f"⚠️ Bot stopped: {e}. Retrying in 3 seconds...")
            time.sleep(3)


if __name__ == "__main__":
    main()
