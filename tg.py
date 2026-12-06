#!/usr/bin/env python3
"""Telegram bridge for the agent.

  tg.py              long-poll the bot; relay the owner's messages to `agent -s tg`
  tg.py send "text"  message the owner (text may also come on stdin)
  tg.py send-file PATH [caption]   send a file (images show as photos)

Polling never waits for the agent: each message is queued for session `tg`, then a background thread runs
`agent -s tg --queued`. If a turn is already running, it takes the message after its current tool call.
"""
import collections, contextlib, logging, subprocess, sys, threading, time, tomllib
from pathlib import Path

import requests

from agent import ROOT, WORKSPACE, enqueue  # agent.py sits next to this file

AGENT = Path(__file__).resolve().parent / "agent.py"
STARTED = time.time()
CFG = tomllib.loads((ROOT / "config.toml").read_text()).get("telegram", {})
API = f"https://api.telegram.org/bot{CFG.get('bot_token', '')}/"
OWNER = int(CFG.get("owner_chat_id") or 0)
log = logging.getLogger("tg")


def call(method, http_timeout=30, **params):
    data = requests.post(API + method, json=params, timeout=http_timeout).json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method}: {data.get('description')}")
    return data["result"]


def send(text):
    text = text.strip() or "(empty reply)"
    while text:  # Telegram's limit is 4096 chars; prefer splitting at a line break
        cut = 4096 if len(text) <= 4096 or text.rfind("\n", 0, 4096) < 2000 else text.rfind("\n", 0, 4096)
        try:
            call("sendMessage", chat_id=OWNER, text=text[:cut], parse_mode="HTML")
        except RuntimeError:  # malformed HTML: send it as plain text rather than lose it
            call("sendMessage", chat_id=OWNER, text=text[:cut])
        text = text[cut:].lstrip("\n")


def send_file(path, caption=""):
    """Send a file: images as photos (shown inline), anything else as a document."""
    path = Path(path)
    photo = path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and path.stat().st_size < 10_000_000
    method, field = ("sendPhoto", "photo") if photo else ("sendDocument", "document")
    with open(path, "rb") as f:
        data = requests.post(API + method, data={"chat_id": OWNER, "caption": caption[:1024]},
                             files={field: (path.name, f)}, timeout=300).json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method}: {data.get('description')}")


def run_agent(*args):
    """Run the agent CLI, showing "typing..." meanwhile. Returns its reply ('' if a running turn took the message)."""
    done = threading.Event()

    def typing():
        while True:
            with contextlib.suppress(Exception):
                call("sendChatAction", chat_id=OWNER, action="typing")
            if done.wait(4):
                return

    threading.Thread(target=typing, daemon=True).start()
    p = subprocess.run([sys.executable, AGENT, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    done.set()
    if p.returncode:
        return f"[agent failed, exit {p.returncode}]\n{p.stderr.strip()[-1500:]}"
    return p.stdout.strip()


def in_background(*args):
    def run():
        try:
            out = run_agent(*args)
            if out and out != "SILENT":
                send(out)
        except Exception as e:
            log.exception("background run failed")
            send(f"[bridge error] {e}")
    threading.Thread(target=run, daemon=True).start()


def status():
    up = int(time.time() - STARTED)
    log_file = ROOT / "logs" / "agent.log"
    tail = "".join(collections.deque(open(log_file, errors="replace"), 15)) if log_file.exists() else "(no log yet)"
    return f"bridge up {up // 86400}d {up % 86400 // 3600}h {up % 3600 // 60}m\n\nlast log lines:\n{tail}"


def download(file_id, name):
    """Save a Telegram file to ~/workspace/inbox/ and return its path."""
    path = call("getFile", file_id=file_id)["file_path"]
    dest = WORKSPACE / "inbox" / f"{time.strftime('%Y%m%d-%H%M%S')}-{Path(name).name}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = requests.get(API.replace("/bot", "/file/bot", 1) + path, timeout=120)
    r.raise_for_status()
    dest.write_bytes(r.content)
    return dest


def handle(msg):
    text = msg.get("text") or msg.get("caption") or ""
    command = text.split()[0].split("@")[0] if text.startswith("/") else ""
    if command == "/new":
        return in_background("--new", "-s", "tg")
    if command == "/status":
        return send(status())
    if command == "/context":
        return in_background("-s", "tg", "--context")
    if command == "/compact":  # optional focus: /compact keep the deployment details
        return in_background("-s", "tg", f"--compact={text.partition(' ')[2].strip()}")
    images, notes = [], []
    if msg.get("photo"):  # sizes ascending; take the largest
        images.append(download(msg["photo"][-1]["file_id"], "photo.jpg"))
    for kind in ("document", "voice", "audio", "video", "video_note"):
        if f := msg.get(kind):
            mime = f.get("mime_type", "")
            path = download(f["file_id"], f.get("file_name") or kind + (Path(mime).suffix if mime else ""))
            if kind == "document" and mime.startswith("image/"):
                images.append(path)
            else:
                notes.append(f"[owner sent a {kind} ({mime or '?'}), saved at {path}]")
    notes += [f"[image attached, also saved at {p}]" for p in images]
    if reply := msg.get("reply_to_message"):  # the owner replied to (or quoted) an earlier message
        quoted = (msg.get("quote") or {}).get("text") or reply.get("text") or reply.get("caption") or "(no text)"
        notes.insert(0, f"[replying to: {quoted[:1000]}]")
    if not text and not notes:
        return send("(unsupported message type)")
    enqueue("tg", "\n".join([text or "(no caption)"] + notes), images)  # here, so messages keep their order
    in_background("-s", "tg", "--no-deliver", "--queued")


def poll():
    log.info("polling for messages from chat %s", OWNER)
    with contextlib.suppress(Exception):  # the menu shown when typing "/" in the chat
        call("setMyCommands", commands=[
            {"command": "new", "description": "Start a fresh conversation"},
            {"command": "compact", "description": "Summarize older messages (optional focus)"},
            {"command": "context", "description": "How much of the context window is used"},
            {"command": "status", "description": "Bridge uptime and recent log"}])
    offset = None
    while True:
        try:
            updates = call("getUpdates", http_timeout=70, offset=offset, timeout=50, allowed_updates=["message"])
        except Exception as e:
            log.warning("getUpdates failed: %s", e)
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            if msg.get("chat", {}).get("id") != OWNER:
                log.warning("ignoring message from another chat: %s", msg.get("chat", {}).get("id"))
                continue
            try:
                handle(msg)
            except Exception as e:
                log.exception("handling message failed")
                with contextlib.suppress(Exception):
                    send(f"[bridge error] {e}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not CFG.get("bot_token") or not OWNER:
        sys.exit("tg.py: set [telegram] bot_token and owner_chat_id in ~/.agent/config.toml")
    if sys.argv[1:2] == ["send-file"]:
        send_file(sys.argv[2], " ".join(sys.argv[3:]))
    elif sys.argv[1:2] == ["send"]:
        send(" ".join(sys.argv[2:]) or sys.stdin.read())
    else:
        poll()


if __name__ == "__main__":
    main()
