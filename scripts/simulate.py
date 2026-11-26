"""Імітація вебхука від Meta — щоб протестувати бота й адмінку без реального Facebook/Instagram.

Приклади:
    python scripts/simulate.py --channel facebook --user 1001 --text "Привіт"
    python scripts/simulate.py --channel instagram --user 2002 --text "Яка ціна?"
    python scripts/simulate.py --url https://your-domain.com/webhook --channel facebook --text "Test"
"""
import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8000/webhook")
parser.add_argument("--channel", choices=["facebook", "instagram"], default="facebook")
parser.add_argument("--user", default="1001", help="PSID / IGSID відправника")
parser.add_argument("--page", default="9999", help="ID сторінки / IG-акаунта")
parser.add_argument("--text", default="Привіт")
args = parser.parse_args()

payload = {
    "object": "page" if args.channel == "facebook" else "instagram",
    "entry": [{
        "id": args.page,
        "time": int(time.time() * 1000),
        "messaging": [{
            "sender": {"id": args.user},
            "recipient": {"id": args.page},
            "timestamp": int(time.time() * 1000),
            "message": {"mid": "sim_" + uuid.uuid4().hex, "text": args.text},
        }],
    }],
}
raw = json.dumps(payload, ensure_ascii=False).encode()
secret = os.getenv("APP_SECRET", "")
headers = {"Content-Type": "application/json"}
if secret:
    headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
else:
    print("⚠ APP_SECRET порожній — запит піде без підпису (працюватиме лише з SKIP_SIGNATURE_CHECK=true)")

r = httpx.post(args.url, content=raw, headers=headers, timeout=15)
print(r.status_code, r.text)
sys.exit(0 if r.status_code == 200 else 1)
