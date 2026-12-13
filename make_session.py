"""Create a Telegram user-session string for the AYAT userbot.

Run this on YOUR OWN phone/PC (for example in Termux):
    pip install telethon
    python make_session.py

You will be asked for API_ID, API_HASH (https://my.telegram.org -> API development tools),
then your phone number and the login code Telegram sends you.
The printed string is like a password for your account: put it ONLY in the
TG_SESSION environment variable on Render and never share it with anyone.
"""
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

api_id = int(input("API_ID: ").strip())
api_hash = input("API_HASH: ").strip()

with TelegramClient(StringSession(), api_id, api_hash) as client:
    print("\nYour TG_SESSION string (keep it secret):\n")
    print(client.session.save())
