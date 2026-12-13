# AYAT — Telegram Relay & Admin Panel

A starter project for a two-group Telegram relay with a username/password web admin panel.

## What this starter does
- Hosts an AYAT admin dashboard on Render.
- Accepts Telegram webhook updates.
- Relays ordinary user text messages from the configured Main Group to the Store Group.
- Stores basic activity logs in SQLite.
- Adds an AYAT branding footer when a Store Group message that is visible to this bot is returned.

## Critical Telegram limitation
Telegram Bot API does not generally deliver messages sent by other bots to your bot. Therefore this starter cannot reliably read arbitrary third-party bot responses in the Store Group. To support those, a separately authorized MTProto user session (with the account owner's consent) or the third-party service's official API is required. Do not attempt to bypass Telegram privacy/security controls.

## Deploy to Render
1. Create a new GitHub repository and upload the contents of this folder.
2. In Render, create a Web Service from that repository. `render.yaml` can configure it.
3. Set these environment variables in Render:
   - `ADMIN_PASSWORD` — choose a strong unique password.
   - `BOT_TOKEN` — token from BotFather.
   - `MAIN_GROUP_ID` — numeric chat ID, usually starts with `-100`.
   - `STORE_GROUP_ID` — numeric chat ID, usually starts with `-100`.
4. Set `ADMIN_USERNAME` to your preferred username (default `ayatadmin`).
5. Deploy. Open `https://YOUR-SERVICE.onrender.com/` and sign in.
6. Set the Telegram webhook after deployment:
   `https://api.telegram.org/bot<BOT_TOKEN>/setWebhook?url=https://YOUR-SERVICE.onrender.com/telegram/webhook&secret_token=<WEBHOOK_SECRET>`
   Use the exact `WEBHOOK_SECRET` value configured in Render. For production, call this endpoint using a secure tool or URL-encode values; do not publish your token.

## Telegram setup
- Add the bot to both groups.
- Give it permission to send messages in both groups.
- For message deletion, grant delete-message permission; deletion is not implemented in this starter yet.
- Disable privacy mode in BotFather only if the bot needs ordinary group messages, then re-add it to the groups. Commands addressed directly to the bot may work without disabling privacy mode.
- Keep the bot token secret.

## Render Free limitations
- Free web services can sleep after inactivity and may take time to wake.
- The local `/tmp` SQLite database is ephemeral and can reset after restarts/redeploys. Use a persistent database for durable production data.
- A free web service is not a reliable always-on background worker. This starter is for testing, not guaranteed 24/7 processing.

## Before production
- Add persistent PostgreSQL storage.
- Implement queue correlation (one request ID per user command).
- Implement controlled cleanup with a delay and only delete messages created by the workflow.
- Add rate limits, CSRF protection, secure secret rotation, and an authorized MTProto integration if required.

## Userbot (reads the Store Group bot's replies)

Telegram bots cannot see messages from other bots, so a user account (Telethon) listens to the Store Group.

1. Get `API_ID` and `API_HASH` at https://my.telegram.org (API development tools).
2. Run locally: `pip install telethon && python make_session.py` and log in with your phone.
3. Put `API_ID`, `API_HASH` and the printed `TG_SESSION` in the Render **Environment** tab only. Never share or commit them.
4. Join the Store Group with that account. The panel shows "Userbot: Online" when it works.

Admin panel features: live status, one-click webhook, test message, group ID finder, login lockout (5 failures / 15 min), CSRF protection.
