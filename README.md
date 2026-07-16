# 🤖 Instagramcoke Telegram Bot

A complete Telegram bot for Instagram username submissions with an admin panel, built with **python-telegram-bot v21+** and **SQLite**.

---

## ✨ Features

| Feature | Details |
|---|---|
| 📱 Submission flow | 3-step guided form (usernames → notes → confirm) |
| 👤 Profile | Shows user info and submission count |
| 📩 Support | Contact information panel |
| 🛠 Admin panel | Stats, submissions viewer, broadcast, users, ban/unban |
| 🚫 Flood protection | 5 messages / 10 seconds per user |
| 🗄 SQLite database | `users`, `submissions`, `banned_users`, `settings` tables |
| 🔁 Auto-registration | Every user is saved on first interaction |
| 📢 Broadcast | Copy any message to all non-banned users |

---

## 🚀 Quick Start (Local)

```bash
# 1. Clone / download the files
# 2. Install dependencies
pip install -r requirements.txt

# 3. Set environment variables
export BOT_TOKEN="your_token_from_botfather"
export ADMIN_ID="your_telegram_user_id"

# 4. Run
python main.py
```

---

## ☁️ Deploy on Railway

1. Push the repo to GitHub (all 4 files).
2. Create a new Railway project → **Deploy from GitHub repo**.
3. Add environment variables in Railway dashboard:
   - `BOT_TOKEN` — from [@BotFather](https://t.me/BotFather)
   - `ADMIN_ID`  — your Telegram numeric user ID (get it from [@userinfobot](https://t.me/userinfobot))
4. Railway will detect the `Procfile` and start the worker automatically.

> **Note:** Railway's free tier restarts dynos periodically. The SQLite file lives on the dyno's ephemeral disk. For a persistent database in production, consider attaching a Railway PostgreSQL plugin and switching the DB layer.

---

## 🗄 Database Schema

```sql
users          (user_id, username, full_name, joined_at, last_seen)
submissions    (id, user_id, ig_usernames, notes, submitted_at, status)
banned_users   (user_id, banned_at, reason)
settings       (key, value)
```

---

## 🛠 Admin Commands

| Command | Description |
|---|---|
| `/admin` | Open admin panel (admin only) |
| `/cancel` | Cancel current operation |

---

## 📁 File Structure

```
main.py          ← entire bot (one file)
requirements.txt ← python-telegram-bot==21.*
Procfile         ← Railway worker definition
README.md        ← this file
```
