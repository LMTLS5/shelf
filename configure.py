#!/usr/bin/env python3
"""Interactive setup of ~/.agent/config.toml: the model API and Telegram. Safe to re-run;
press Enter to keep a current value. Run it while the bridge is stopped.
--if-needed: do nothing when everything is already set (used by install.sh)."""
import json, re, sys, tomllib
from pathlib import Path

import requests

CONFIG = Path.home() / ".agent" / "config.toml"


def ask(label, current, secret=False):
    shown = ("set" if current else "") if secret else current
    return input(f"{label} [{shown}]: ").strip() or current


def check_model(m):
    """List the server's models, or explain why we couldn't."""
    headers = {"Authorization": f"Bearer {m['api_key']}"} if m["api_key"] else {}
    try:
        r = requests.get(m["base_url"] + "/models", headers=headers, timeout=10)
        r.raise_for_status()
        return [x["id"] for x in r.json().get("data", [])]
    except Exception as e:
        print(f"  can't list models at {m['base_url']}/models: {e}")
        return None


def wait_for_owner(api, bot):
    """The owner messages the bot; return their chat (and consume that update so the bridge ignores it)."""
    # A reused bot may have a webhook or stale messages from earlier use: remove both.
    requests.post(api + "deleteWebhook", json={"drop_pending_updates": True}, timeout=10)
    print(f"  Now send any message to @{bot} from your own Telegram account...")
    while True:
        r = requests.get(api + "getUpdates", params={"timeout": 30}, timeout=40).json()
        if not r.get("ok"):
            raise SystemExit(f"  getUpdates failed: {r.get('description')}\n"
                             "  Another program is probably using this bot (an old test script?). Stop it and re-run.")
        for u in r["result"]:
            if chat := u.get("message", {}).get("chat"):
                requests.get(api + "getUpdates", params={"offset": u["update_id"] + 1}, timeout=10)
                return chat


def main():
    text = CONFIG.read_text()
    cfg = tomllib.loads(text)
    m, t = cfg["model"], cfg["telegram"]
    if "--if-needed" in sys.argv and m["model"] and t["bot_token"] and t["owner_chat_id"]:
        print(f"already configured (model {m['model']}). To change settings: python3 {Path(__file__).resolve()}")
        return

    print("== model (any OpenAI-compatible API)")
    while True:
        m["base_url"] = ask("base URL", m["base_url"]).rstrip("/")
        m["api_key"] = ask("API key (blank if none)", m["api_key"], secret=True)
        models = check_model(m)
        if models is not None or input("  use it anyway? [y/N] ").lower() == "y":
            break
    if models:
        print("  available:", ", ".join(models))
    m["model"] = ask("model", m["model"] or (models[0] if models else ""))
    m["context_window"] = int(ask("context window (tokens)", str(m["context_window"])))

    print("== telegram")
    while True:
        t["bot_token"] = ask("bot token (from @BotFather)", t["bot_token"], secret=True)
        api = f"https://api.telegram.org/bot{t['bot_token']}/"
        me = requests.get(api + "getMe", timeout=10).json()
        if me.get("ok"):
            break
        print(f"  token rejected: {me.get('description')}")
        t["bot_token"] = ""
    bot = me["result"]["username"]
    if not t["owner_chat_id"] or input(f"  owner chat id is {t['owner_chat_id']}; detect it again? [y/N] ").lower() == "y":
        chat = wait_for_owner(api, bot)
        t["owner_chat_id"] = chat["id"]
        print(f"  owner: {chat.get('first_name') or chat.get('title')} (chat id {chat['id']})")

    # Replace values in place, so the file keeps its comments and layout.
    for section, values in (("model", m), ("telegram", t)):
        for key, value in values.items():
            text = re.sub(rf"(?m)^{key}\s*=.*$", f"{key} = {json.dumps(value)}", text, count=1)
    CONFIG.write_text(text)
    requests.post(api + "sendMessage", json={"chat_id": t["owner_chat_id"],
                  "text": f"shelf is set up, using model {m['model']}. Say hi!"}, timeout=10)
    print(f"saved {CONFIG}; sent a test message to the owner")


if __name__ == "__main__":
    main()
