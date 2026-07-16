"""
Instagramcoke Telegram Bot
==========================
A complete Telegram bot for Instagram username submissions with admin panel.

Requirements:
    pip install python-telegram-bot==21.* aiosqlite

Environment Variables:
    BOT_TOKEN   - Your Telegram bot token (from @BotFather)
    ADMIN_ID    - Your Telegram user ID (integer)

Deployment:
    - GitHub: Push this file and a requirements.txt
    - Railway: Set BOT_TOKEN and ADMIN_ID as environment variables, then deploy
"""

import os
import logging
import sqlite3
import asyncio
from datetime import datetime, date
from functools import wraps
from typing import Optional

from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    KeyboardButton,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)
from telegram.constants import ParseMode

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BOT_TOKEN: str = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
ADMIN_ID: int = int(os.environ.get("ADMIN_ID", "0"))  # Set your Telegram user ID
DB_PATH: str = "database.db"

# Flood protection: max messages per user within the window
FLOOD_LIMIT: int = 5           # max messages
FLOOD_WINDOW: int = 10         # seconds

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Conversation states
# ---------------------------------------------------------------------------

# Submission flow
(
    SUBMIT_USERNAMES,
    SUBMIT_NOTES,
    SUBMIT_CONFIRM,
) = range(3)

# Admin broadcast flow
BROADCAST_MESSAGE = 10

# Admin ban/unban flows
ADMIN_BAN_INPUT = 11
ADMIN_UNBAN_INPUT = 12

# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db() -> sqlite3.Connection:
    """Return a SQLite connection with row factory enabled."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create all required tables if they don't exist."""
    conn = get_db()
    cur = conn.cursor()

    # Users table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id     INTEGER PRIMARY KEY,
            username    TEXT,
            full_name   TEXT,
            joined_at   TEXT DEFAULT (datetime('now')),
            last_seen   TEXT DEFAULT (datetime('now'))
        )
    """)

    # Submissions table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL,
            ig_usernames    TEXT NOT NULL,
            notes           TEXT,
            submitted_at    TEXT DEFAULT (datetime('now')),
            status          TEXT DEFAULT 'pending',
            FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """)

    # Banned users table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS banned_users (
            user_id     INTEGER PRIMARY KEY,
            banned_at   TEXT DEFAULT (datetime('now')),
            reason      TEXT
        )
    """)

    # Settings table (key-value store)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key     TEXT PRIMARY KEY,
            value   TEXT
        )
    """)

    conn.commit()
    conn.close()
    logger.info("✅ Database initialised.")


def register_user(user) -> None:
    """Insert or update a user record."""
    conn = get_db()
    conn.execute("""
        INSERT INTO users (user_id, username, full_name, last_seen)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(user_id) DO UPDATE SET
            username  = excluded.username,
            full_name = excluded.full_name,
            last_seen = datetime('now')
    """, (user.id, user.username, user.full_name))
    conn.commit()
    conn.close()


def is_banned(user_id: int) -> bool:
    """Return True if the user is currently banned."""
    conn = get_db()
    row = conn.execute(
        "SELECT 1 FROM banned_users WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return row is not None


def save_submission(user_id: int, ig_usernames: str, notes: str) -> int:
    """Insert a submission and return its ID."""
    conn = get_db()
    cur = conn.execute("""
        INSERT INTO submissions (user_id, ig_usernames, notes)
        VALUES (?, ?, ?)
    """, (user_id, ig_usernames, notes or ""))
    conn.commit()
    sub_id = cur.lastrowid
    conn.close()
    return sub_id


def get_statistics() -> dict:
    """Return a dict with various statistics."""
    conn = get_db()
    today = date.today().isoformat()

    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_subs  = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
    today_users = conn.execute(
        "SELECT COUNT(*) FROM users WHERE DATE(last_seen) = ?", (today,)
    ).fetchone()[0]
    today_subs  = conn.execute(
        "SELECT COUNT(*) FROM submissions WHERE DATE(submitted_at) = ?", (today,)
    ).fetchone()[0]
    banned_count = conn.execute("SELECT COUNT(*) FROM banned_users").fetchone()[0]

    conn.close()
    return {
        "total_users": total_users,
        "total_subs": total_subs,
        "today_users": today_users,
        "today_subs": today_subs,
        "banned_count": banned_count,
    }


def get_new_submissions(limit: int = 10) -> list:
    """Return the most recent submissions with user info."""
    conn = get_db()
    rows = conn.execute("""
        SELECT s.id, s.user_id, u.username, u.full_name,
               s.ig_usernames, s.notes, s.submitted_at
        FROM submissions s
        JOIN users u ON u.user_id = s.user_id
        ORDER BY s.id DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return rows


def get_all_user_ids() -> list[int]:
    """Return all user IDs for broadcasting."""
    conn = get_db()
    rows = conn.execute(
        "SELECT user_id FROM users WHERE user_id NOT IN (SELECT user_id FROM banned_users)"
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


# ---------------------------------------------------------------------------
# Flood protection
# ---------------------------------------------------------------------------

_flood_cache: dict[int, list[float]] = {}


def flood_check(user_id: int) -> bool:
    """Return True if the user is sending too fast."""
    now = asyncio.get_event_loop().time()
    times = _flood_cache.get(user_id, [])
    # Keep only timestamps within the window
    times = [t for t in times if now - t < FLOOD_WINDOW]
    times.append(now)
    _flood_cache[user_id] = times
    return len(times) > FLOOD_LIMIT


# ---------------------------------------------------------------------------
# Decorators / guards
# ---------------------------------------------------------------------------

def admin_only(func):
    """Decorator: restrict handler to ADMIN_ID only."""
    @wraps(func)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if user.id != ADMIN_ID:
            await update.effective_message.reply_text(
                "⛔ You don't have permission to use this command."
            )
            return
        return await func(update, ctx, *args, **kwargs)
    return wrapper


def ban_and_flood_guard(func):
    """Decorator: block banned users and flood spammers."""
    @wraps(func)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if user is None:
            return

        if is_banned(user.id):
            await update.effective_message.reply_text(
                "🚫 You have been banned from using this bot."
            )
            return

        if flood_check(user.id):
            await update.effective_message.reply_text(
                "⏳ You're sending messages too fast. Please wait a moment."
            )
            return

        return await func(update, ctx, *args, **kwargs)
    return wrapper


# ---------------------------------------------------------------------------
# Keyboards
# ---------------------------------------------------------------------------

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton("📱 Instagramcoke")],
        [KeyboardButton("👤 Profile"), KeyboardButton("📩 Support")],
    ],
    resize_keyboard=True,
)


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Statistics",       callback_data="admin_stats")],
        [InlineKeyboardButton("📥 New Submissions",  callback_data="admin_subs")],
        [InlineKeyboardButton("📢 Broadcast",        callback_data="admin_broadcast")],
        [InlineKeyboardButton("👥 Users",            callback_data="admin_users")],
        [InlineKeyboardButton("🚫 Ban User",         callback_data="admin_ban")],
        [InlineKeyboardButton("✅ Unban User",       callback_data="admin_unban")],
    ])


# ---------------------------------------------------------------------------
# /start handler
# ---------------------------------------------------------------------------

@ban_and_flood_guard
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Welcome the user and show the main keyboard."""
    user = update.effective_user
    register_user(user)

    welcome = (
        f"👋 *Welcome to Instagramcoke*\n\n"
        f"This bot lets you submit Instagram usernames for review or support.\n\n"
        f"Use the menu below to get started! 👇"
    )

    await update.message.reply_text(
        welcome,
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=MAIN_KEYBOARD,
    )


# ---------------------------------------------------------------------------
# 📱 Instagramcoke button → start of submission ConversationHandler
# ---------------------------------------------------------------------------

@ban_and_flood_guard
async def btn_instagramcoke(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Show the submission welcome screen."""
    register_user(update.effective_user)

    text = (
        "🤖 *Instagram Username Submission*\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "Welcome! 👋\n\n"
        "Press *Start Submission* below to continue."
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("▶️ Start Submission", callback_data="start_submission")]
    ])

    await update.message.reply_text(
        text,
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=keyboard,
    )
    return ConversationHandler.END  # Callback will take over


@ban_and_flood_guard
async def cb_start_submission(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Step 1 / 3 — ask for Instagram usernames."""
    query = update.callback_query
    await query.answer()

    text = (
        "📝 *Step 1 / 3*\n\n"
        "Send one or more Instagram usernames.\n\n"
        "*Example:*\n"
        "`user1`\n\n"
        "or\n\n"
        "`user1\nuser2\nuser3`"
    )
    await query.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    return SUBMIT_USERNAMES


async def step_usernames(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Save usernames and advance to step 2."""
    usernames = update.message.text.strip()
    ctx.user_data["ig_usernames"] = usernames

    text = (
        "📝 *Step 2 / 3*\n\n"
        "Write any notes or comments.\n\n"
        "_(This field is optional — send a dash `-` to skip)_"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    return SUBMIT_NOTES


async def step_notes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Save notes and advance to confirmation."""
    notes = update.message.text.strip()
    ctx.user_data["notes"] = "" if notes == "-" else notes

    ig_usernames = ctx.user_data.get("ig_usernames", "")
    notes_display = ctx.user_data["notes"] or "_None_"

    text = (
        "📝 *Step 3 / 3 — Confirm Your Submission*\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📌 *Usernames:*\n`{ig_usernames}`\n\n"
        f"🗒 *Notes:*\n{notes_display}\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "Ready to submit?"
    )
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Submit",  callback_data="submit_confirm"),
            InlineKeyboardButton("❌ Cancel",  callback_data="submit_cancel"),
        ]
    ])
    await update.message.reply_text(
        text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard
    )
    return SUBMIT_CONFIRM


async def cb_submit_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Persist the submission and thank the user."""
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    ig_usernames = ctx.user_data.get("ig_usernames", "")
    notes        = ctx.user_data.get("notes", "")

    save_submission(user.id, ig_usernames, notes)
    ctx.user_data.clear()

    await query.message.reply_text(
        "✅ *Your submission has been received successfully.*\n\n"
        "Our team will review it soon. Thank you! 🙏",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=MAIN_KEYBOARD,
    )

    # Notify admin
    try:
        await ctx.bot.send_message(
            ADMIN_ID,
            f"📥 *New Submission*\n\n"
            f"👤 From: [{user.full_name}](tg://user?id={user.id})\n"
            f"🆔 ID: `{user.id}`\n"
            f"📌 Usernames: `{ig_usernames}`\n"
            f"🗒 Notes: {notes or 'None'}",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as e:
        logger.warning(f"Could not notify admin: {e}")

    return ConversationHandler.END


async def cb_submit_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Cancel the submission."""
    query = update.callback_query
    await query.answer()
    ctx.user_data.clear()

    await query.message.reply_text(
        "❌ *Submission cancelled.*\n\nYou can start again any time.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=MAIN_KEYBOARD,
    )
    return ConversationHandler.END


async def conv_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Generic cancel command inside any conversation."""
    ctx.user_data.clear()
    await update.message.reply_text(
        "❌ Operation cancelled.", reply_markup=MAIN_KEYBOARD
    )
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# 👤 Profile button
# ---------------------------------------------------------------------------

@ban_and_flood_guard
async def btn_profile(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show user's profile and submission count."""
    user = update.effective_user
    register_user(user)

    conn = get_db()
    sub_count = conn.execute(
        "SELECT COUNT(*) FROM submissions WHERE user_id = ?", (user.id,)
    ).fetchone()[0]
    joined_at = conn.execute(
        "SELECT joined_at FROM users WHERE user_id = ?", (user.id,)
    ).fetchone()
    conn.close()

    joined_str = joined_at[0][:10] if joined_at else "Unknown"
    username_display = f"@{user.username}" if user.username else "_Not set_"

    text = (
        "👤 *Your Profile*\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 *User ID:* `{user.id}`\n"
        f"📛 *Name:* {user.full_name}\n"
        f"🔗 *Username:* {username_display}\n"
        f"📅 *Joined:* {joined_str}\n"
        f"📬 *Total Submissions:* {sub_count}\n\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


# ---------------------------------------------------------------------------
# 📩 Support button
# ---------------------------------------------------------------------------

@ban_and_flood_guard
async def btn_support(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show support information."""
    await update.message.reply_text(
        "📩 *Support*\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "Need help? Reach out and we'll get back to you as soon as possible.\n\n"
        "📧 You can use the submission form to send us a message, "
        "or contact the admin directly.\n\n"
        "━━━━━━━━━━━━━━━━━━━━",
        parse_mode=ParseMode.MARKDOWN,
    )


# ---------------------------------------------------------------------------
# /admin command
# ---------------------------------------------------------------------------

@admin_only
async def cmd_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the admin panel."""
    await update.message.reply_text(
        "🛠 *Admin Panel*\n\n"
        "Welcome back, admin! Choose an action below:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=admin_keyboard(),
    )


# ---------------------------------------------------------------------------
# Admin callbacks
# ---------------------------------------------------------------------------

@admin_only
async def cb_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> Optional[int]:
    """Route admin inline button presses."""
    query = update.callback_query
    await query.answer()
    data = query.data

    # ── Statistics ──────────────────────────────────────────────────────────
    if data == "admin_stats":
        s = get_statistics()
        text = (
            "📊 *Statistics*\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 *Total Users:*       {s['total_users']}\n"
            f"📬 *Total Submissions:* {s['total_subs']}\n\n"
            f"🗓 *Today's Users:*       {s['today_users']}\n"
            f"📥 *Today's Submissions:* {s['today_subs']}\n\n"
            f"🚫 *Banned Users:*     {s['banned_count']}\n\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
        await query.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

    # ── New Submissions ──────────────────────────────────────────────────────
    elif data == "admin_subs":
        rows = get_new_submissions(limit=10)
        if not rows:
            await query.message.reply_text("📭 No submissions yet.")
            return

        lines = ["📥 *Latest Submissions* (up to 10)\n\n━━━━━━━━━━━━━━━━━━━━\n"]
        for row in rows:
            tg_name = row["full_name"] or "Unknown"
            tg_user = f"@{row['username']}" if row["username"] else "—"
            lines.append(
                f"🆔 *ID:* `{row['user_id']}`\n"
                f"👤 *Name:* {tg_name}  ({tg_user})\n"
                f"📌 *Usernames:* `{row['ig_usernames']}`\n"
                f"🗒 *Notes:* {row['notes'] or '—'}\n"
                f"🕒 *Time:* {row['submitted_at'][:16]}\n"
                "──────────────────────\n"
            )
        await query.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.MARKDOWN
        )

    # ── Broadcast – trigger conversation ────────────────────────────────────
    elif data == "admin_broadcast":
        await query.message.reply_text(
            "📢 *Broadcast*\n\n"
            "Send me the message you want to broadcast to all users.\n\n"
            "_(Send /cancel to abort)_",
            parse_mode=ParseMode.MARKDOWN,
        )
        return BROADCAST_MESSAGE

    # ── Users list ───────────────────────────────────────────────────────────
    elif data == "admin_users":
        conn = get_db()
        rows = conn.execute(
            "SELECT user_id, username, full_name, joined_at FROM users ORDER BY joined_at DESC LIMIT 20"
        ).fetchall()
        conn.close()

        if not rows:
            await query.message.reply_text("👥 No users yet.")
            return

        lines = ["👥 *Users* (latest 20)\n\n━━━━━━━━━━━━━━━━━━━━\n"]
        for row in rows:
            uname = f"@{row['username']}" if row["username"] else "—"
            lines.append(
                f"• `{row['user_id']}` — {row['full_name']} ({uname})\n"
                f"  Joined: {row['joined_at'][:10]}"
            )
        await query.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.MARKDOWN
        )

    # ── Ban – trigger conversation ───────────────────────────────────────────
    elif data == "admin_ban":
        await query.message.reply_text(
            "🚫 *Ban User*\n\n"
            "Send the *User ID* of the user to ban.\n\n"
            "_(Send /cancel to abort)_",
            parse_mode=ParseMode.MARKDOWN,
        )
        return ADMIN_BAN_INPUT

    # ── Unban – trigger conversation ─────────────────────────────────────────
    elif data == "admin_unban":
        await query.message.reply_text(
            "✅ *Unban User*\n\n"
            "Send the *User ID* of the user to unban.\n\n"
            "_(Send /cancel to abort)_",
            parse_mode=ParseMode.MARKDOWN,
        )
        return ADMIN_UNBAN_INPUT


# ---------------------------------------------------------------------------
# Admin conversation steps (broadcast / ban / unban)
# ---------------------------------------------------------------------------

async def admin_broadcast_message(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> int:
    """Receive broadcast text and send to all users."""
    msg = update.message
    user_ids = get_all_user_ids()
    success, failed = 0, 0

    await msg.reply_text(
        f"📤 Sending to {len(user_ids)} users… please wait."
    )

    for uid in user_ids:
        try:
            await ctx.bot.copy_message(
                chat_id=uid,
                from_chat_id=msg.chat_id,
                message_id=msg.message_id,
            )
            success += 1
        except Exception:
            failed += 1

    await msg.reply_text(
        f"✅ *Broadcast complete!*\n\n"
        f"📬 Delivered: {success}\n"
        f"❌ Failed: {failed}",
        parse_mode=ParseMode.MARKDOWN,
    )
    return ConversationHandler.END


async def admin_ban_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Ban a user by ID."""
    try:
        target_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("⚠️ Invalid ID. Send a numeric User ID.")
        return ADMIN_BAN_INPUT

    conn = get_db()
    conn.execute(
        "INSERT OR IGNORE INTO banned_users (user_id) VALUES (?)", (target_id,)
    )
    conn.commit()
    conn.close()

    await update.message.reply_text(
        f"🚫 User `{target_id}` has been *banned*.",
        parse_mode=ParseMode.MARKDOWN,
    )

    try:
        await ctx.bot.send_message(
            target_id,
            "🚫 You have been banned from this bot."
        )
    except Exception:
        pass

    return ConversationHandler.END


async def admin_unban_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Unban a user by ID."""
    try:
        target_id = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("⚠️ Invalid ID. Send a numeric User ID.")
        return ADMIN_UNBAN_INPUT

    conn = get_db()
    conn.execute(
        "DELETE FROM banned_users WHERE user_id = ?", (target_id,)
    )
    conn.commit()
    conn.close()

    await update.message.reply_text(
        f"✅ User `{target_id}` has been *unbanned*.",
        parse_mode=ParseMode.MARKDOWN,
    )

    try:
        await ctx.bot.send_message(
            target_id,
            "✅ Your ban has been lifted. Welcome back!"
        )
    except Exception:
        pass

    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Error handler
# ---------------------------------------------------------------------------

async def error_handler(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Log errors and inform the user something went wrong."""
    logger.error("Exception while handling update:", exc_info=ctx.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(
            "⚠️ An unexpected error occurred. Please try again later."
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    """Build the application and start polling."""
    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    # ── Submission ConversationHandler ───────────────────────────────────────
    submission_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(cb_start_submission, pattern="^start_submission$")
        ],
        states={
            SUBMIT_USERNAMES: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, step_usernames)
            ],
            SUBMIT_NOTES: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, step_notes)
            ],
            SUBMIT_CONFIRM: [
                CallbackQueryHandler(cb_submit_confirm, pattern="^submit_confirm$"),
                CallbackQueryHandler(cb_submit_cancel, pattern="^submit_cancel$"),
            ],
        },
        fallbacks=[CommandHandler("cancel", conv_cancel)],
        per_message=False,
    )

    # ── Admin ConversationHandler ────────────────────────────────────────────
    admin_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(cb_admin, pattern="^admin_")
        ],
        states={
            BROADCAST_MESSAGE: [
                MessageHandler(filters.ALL & ~filters.COMMAND, admin_broadcast_message)
            ],
            ADMIN_BAN_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_ban_input)
            ],
            ADMIN_UNBAN_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_unban_input)
            ],
        },
        fallbacks=[CommandHandler("cancel", conv_cancel)],
        per_message=False,
    )

    # ── Register handlers ────────────────────────────────────────────────────
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("admin", cmd_admin))

    # Reply keyboard buttons
    app.add_handler(
        MessageHandler(filters.Regex("^📱 Instagramcoke$"), btn_instagramcoke)
    )
    app.add_handler(
        MessageHandler(filters.Regex("^👤 Profile$"), btn_profile)
    )
    app.add_handler(
        MessageHandler(filters.Regex("^📩 Support$"), btn_support)
    )

    # Conversations (order matters — specific before general)
    app.add_handler(submission_conv)
    app.add_handler(admin_conv)

    # Error handler
    app.add_error_handler(error_handler)

    # ── Start ────────────────────────────────────────────────────────────────
    logger.info("🚀 Bot is running…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
