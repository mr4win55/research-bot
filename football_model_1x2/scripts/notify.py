"""Send a text message through the Telegram Bot API.

Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (or ALLOWED_CHAT_ID) from the
environment. Prints a clear note and returns False when they are missing, so a
caller can run without Telegram and still finish.

usage:
  python scripts/notify.py "hello"
"""
import json
import os
import sys
import urllib.parse
import urllib.request

MAX_LEN = 4000


def send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = (os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("ALLOWED_CHAT_ID") or "").strip()
    if not token or not chat:
        print("telegram: skipped (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set)")
        return False
    if len(text) > MAX_LEN:
        text = text[: MAX_LEN - 20] + "\n... (truncated)"
    payload = urllib.parse.urlencode({
        "chat_id": chat, "text": text, "disable_web_page_preview": "true",
    }).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=payload), timeout=30) as r:
            ok = json.loads(r.read()).get("ok", False)
    except Exception as e:
        print(f"telegram: send failed: {e}")
        return False
    print("telegram: sent" if ok else "telegram: API answered not ok")
    return ok


if __name__ == "__main__":
    msg = " ".join(sys.argv[1:]) or "test"
    sys.exit(0 if send(msg) else 1)
