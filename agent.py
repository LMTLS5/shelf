#!/usr/bin/env python3
"""agent: a minimal personal agent. One bash tool, one loop, skills as markdown files.

usage: agent [-s SESSION] [--deliver | --no-deliver] [--new] [--image FILE] [--] "message"
       echo "message" | agent -s SESSION
       agent -s SESSION --queued     # only run what is already queued (used by tg.py)

Messages are queued per session. If a turn is already running there, it picks the message up after
its current tool call (and this process exits silently); otherwise this process runs the turn.
"""
import argparse, base64, contextlib, datetime, fcntl, json, logging, mimetypes, os, re, signal
import socket, subprocess, sys, tempfile, tomllib
from pathlib import Path

import requests
import yaml

HOME = Path.home()
ROOT = HOME / ".agent"
SESSIONS = ROOT / "sessions"
WORKSPACE = HOME / "workspace"
SKILL_DIRS = [ROOT / "skills", HOME / ".agents" / "skills"]  # on a name clash the first one wins
HERE = Path(__file__).resolve().parent
log = logging.getLogger("agent")
VISION = True  # set False for the rest of the run once the model rejects image input

DEFAULTS = {
    "model": {"base_url": "http://localhost:8000/v1", "model": "", "api_key": "", "context_window": 128000},
    "limits": {"max_steps": 50, "max_output_chars": 16000, "bash_timeout_default": 120, "compact_at": 0.7},
}

BASH_TOOL = {"type": "function", "function": {
    "name": "bash",
    "description": "Run a bash command on this machine as the owner's user. cwd is ~/workspace. "
                   "Use cat/sed/heredocs for files. Append & and redirect output for long jobs.",
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"},
        "timeout": {"type": "integer", "description": "seconds, default 120, max 1800"}},
        "required": ["command"]}}}

COMPACT_PROMPT = (
    "[harness] The context window is nearly full and this transcript is about to be archived. "
    "First, use bash to save any durable facts worth keeping (preferences, decisions, ongoing commitments) "
    "into memory. Then reply with a concise summary of the session so far: what was discussed and decided, "
    "the current state, open tasks, and exact details needed to continue any work in progress.")


def load_config():
    path = ROOT / "config.toml"
    user = tomllib.loads(path.read_text()) if path.exists() else {}
    return {k: {**v, **user.get(k, {})} for k, v in DEFAULTS.items()}


@contextlib.contextmanager
def locked(path):
    """Hold an exclusive lock on `path`, waiting as long as it takes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # released when the file is closed
        yield


# ---------- model (OpenAI-compatible chat completions; swap this section for other APIs) ----------

def inline_images(msg):
    """Transcripts store images as file:// URLs; send them as data URLs, or as a note if we can't."""
    if not isinstance(msg.get("content"), list):
        return msg
    parts = []
    for part in msg["content"]:
        url = part.get("image_url", {}).get("url", "")
        if url.startswith("file://"):
            path = Path(url[7:])
            if VISION and path.exists():
                data = base64.b64encode(path.read_bytes()).decode()
                mime = mimetypes.guess_type(path)[0] or "image/jpeg"
                part = {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
            else:
                part = {"type": "text", "text": f"[image {path}: not viewable]"}
        parts.append(part)
    return {**msg, "content": parts}


def llm(cfg, system, messages, tools=True):
    global VISION
    m = cfg["model"]
    body = {"model": m["model"],
            "messages": [{"role": "system", "content": system}] + [inline_images(x) for x in messages]}
    if tools:
        body["tools"] = [BASH_TOOL]
    headers = {"Authorization": f"Bearer {m['api_key']}"} if m["api_key"] else {}
    r = requests.post(m["base_url"].rstrip("/") + "/chat/completions", json=body, headers=headers, timeout=(10, 900))
    if r.status_code >= 400 and VISION and "image" in r.text.lower():
        log.warning("model rejected image input; continuing without images")
        VISION = False
        return llm(cfg, system, messages, tools)
    if r.status_code >= 400:
        raise RuntimeError(f"model API HTTP {r.status_code}: {r.text[:500]}")
    msg = r.json()["choices"][0]["message"]
    out = {"role": "assistant", "content": msg.get("content") or ""}
    if tools and msg.get("tool_calls"):
        out["tool_calls"] = [{"id": c.get("id") or f"call_{i}", "type": "function", "function": {
            "name": c["function"]["name"], "arguments": c["function"].get("arguments") or "{}"}}
            for i, c in enumerate(msg["tool_calls"])]
    return out


# ---------- the bash tool ----------

def run_bash(cfg, sid, command, timeout=None):
    lim = cfg["limits"]
    timeout = max(1, min(int(timeout or lim["bash_timeout_default"]), 1800))
    # ~/bin has `agent` and `tg.py`; ~/.agent/venv (made by install.sh) lets skills `pip install` what they need.
    path = f"{HOME}/bin:{ROOT}/venv/bin:{os.environ.get('PATH', '/usr/bin:/bin')}"
    env = {**os.environ, "AGENT_SESSION": sid, "PATH": path}
    # Output goes to a temp file, not a pipe, so `cmd &` jobs that keep the fd open don't block us.
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(["bash", "-lc", command], cwd=WORKSPACE, env=env, stdin=subprocess.DEVNULL,
                             stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            tail = f"[exit {p.wait(timeout)}]"
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            tail = f"[timed out after {timeout}s]\n[exit {p.wait()}]"
        out.seek(0)
        text = out.read().decode(errors="replace")
    half = lim["max_output_chars"] // 2
    if len(text) > 2 * half:
        text = f"{text[:half]}\n[... {len(text) - 2 * half} chars truncated ...]\n{text[-half:]}"
    return f"{text}\n{tail}"


def exec_call(cfg, sid, call):
    try:
        args = json.loads(call["function"]["arguments"])
        command = args["command"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        return f'error: bad arguments ({e}); the only tool is bash, called with {{"command": "..."}}'
    log.info("bash: %s", command[:300].replace("\n", "\\n"))
    return run_bash(cfg, sid, command, args.get("timeout"))


# ---------- system prompt ----------

def skills():
    """Skill catalog (agentskills.io format): name -> (description, path of SKILL.md)."""
    found = {}
    for base in SKILL_DIRS:
        for p in sorted(base.glob("*/SKILL.md")):
            try:
                meta = yaml.safe_load(p.read_text(encoding="utf-8-sig").split("---")[1])
                found.setdefault(meta["name"], (" ".join(meta["description"].split()), p))
            except Exception as e:  # no frontmatter, bad YAML, or no name/description
                log.warning("skipping skill %s: %r", p, e)
    return found


def system_prompt(sid):
    read = lambda p: p.read_text(errors="replace").strip() if p.exists() else ""
    now = datetime.datetime.now().astimezone()
    catalog = "\n".join(f"- {name}: {desc} ({str(p).replace(str(HOME), '~', 1)})"
                        for name, (desc, p) in skills().items())
    return "\n\n".join([
        read(ROOT / "SYSTEM.md"),
        f"# Environment\nNow: {now:%Y-%m-%d %H:%M %Z (%A)}\nHost: {socket.gethostname()}\nAGENT_SESSION: {sid}",
        "# Memory index (~/.agent/memory.md)\n" + (read(ROOT / "memory.md") or "(empty)"),
        "# Skills\nWhen a task matches a skill, `cat` its SKILL.md first. Paths inside a skill are relative "
        "to its folder; your cwd is ~/workspace, so use full paths.\n" + (catalog or "(none)"),
    ])


# ---------- transcript and inbox ----------

def tpath(sid):
    return SESSIONS / f"{sid}.jsonl"


def append(sid, msgs, msg):
    msgs.append(msg)
    with open(tpath(sid), "a") as f:
        f.write(json.dumps(msg, ensure_ascii=False) + "\n")


def load(sid):
    lines = tpath(sid).read_text().splitlines() if tpath(sid).exists() else []
    msgs = [json.loads(line) for line in lines if line.strip()]
    # A crash mid-turn can leave tool calls without results; most servers reject that.
    calls = next((m["tool_calls"] for m in reversed(msgs) if m.get("tool_calls")), [])
    answered = {m.get("tool_call_id") for m in msgs}
    for c in calls:
        if c["id"] not in answered:
            append(sid, msgs, {"role": "tool", "tool_call_id": c["id"], "content": "[interrupted: no result]"})
    return msgs


def archive(sid):
    if tpath(sid).exists():
        dest = SESSIONS / "archive" / f"{sid}-{datetime.datetime.now():%Y%m%d-%H%M%S}.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        tpath(sid).rename(dest)
        return dest


def enqueue(sid, text, images=()):
    """Queue a user message for the session. Images are kept as file:// URLs."""
    content = text
    if images:
        content = [{"type": "text", "text": text}] + [
            {"type": "image_url", "image_url": {"url": f"file://{Path(i).resolve()}"}} for i in images]
    with locked(SESSIONS / f"{sid}.inbox.lock"), open(SESSIONS / f"{sid}.inbox", "a") as f:
        f.write(json.dumps(content, ensure_ascii=False) + "\n")


def drain(sid, note=""):
    """Take every queued message, merged into one user message (None if the inbox is empty)."""
    inbox = SESSIONS / f"{sid}.inbox"
    with locked(SESSIONS / f"{sid}.inbox.lock"):
        items = [json.loads(line) for line in inbox.read_text().splitlines()] if inbox.exists() else []
        inbox.unlink(missing_ok=True)
    if not items:
        return None
    if all(isinstance(c, str) for c in items):
        return {"role": "user", "content": note + "\n\n".join(items)}
    parts = [{"type": "text", "text": note}] if note else []
    for c in items:
        parts += [{"type": "text", "text": c}] if isinstance(c, str) else c
    return {"role": "user", "content": parts}


def text_of(msg):
    c = msg["content"]
    return c if isinstance(c, str) else "\n".join(p["text"] for p in c if p["type"] == "text")


# ---------- the loop ----------

def compact(cfg, sid, msgs, request):
    log.info("compacting")
    append(sid, msgs, {"role": "user", "content": COMPACT_PROMPT})
    summary = run_turn(cfg, sid, msgs, request, max_steps=8, compacting=True)
    dest = archive(sid)
    new = []
    append(sid, new, {"role": "user", "content":
        f"[harness] Summary of the earlier conversation (full transcript: {dest}):\n\n{summary}\n\n"
        f"The request currently being worked on was:\n{request}\n\nContinue working on it."})
    return new


def run_turn(cfg, sid, msgs, request, max_steps, compacting=False):
    budget = cfg["limits"]["compact_at"] * cfg["model"]["context_window"] * 4  # in chars, ~4 per token
    steps = 0
    while True:
        if not compacting and len(system_prompt(sid)) + len(json.dumps(msgs)) > budget:
            msgs = compact(cfg, sid, msgs, request)
        if steps >= max_steps:
            append(sid, msgs, {"role": "user", "content": "[harness] Step limit reached. Give your final answer now, without tools."})
        resp = llm(cfg, system_prompt(sid), msgs, tools=steps < max_steps)
        append(sid, msgs, resp)
        steps += 1
        if not resp.get("tool_calls"):
            return re.sub(r"<think>.*?</think>", "", resp["content"], flags=re.S).strip()
        for call in resp["tool_calls"]:
            append(sid, msgs, {"role": "tool", "tool_call_id": call["id"], "content": exec_call(cfg, sid, call)})
        # Messages that arrived while the tools ran join this turn, with a fresh step budget.
        if not compacting and (new := drain(sid, "[harness] New message(s) arrived while you were working:\n\n")):
            log.info("mid-turn message: %s", text_of(new)[:200].replace("\n", "\\n"))
            append(sid, msgs, new)
            request += "\n\n" + text_of(new)
            steps = 0


def commit(sid):
    git = ["git", "-C", str(ROOT), "-c", "user.name=agent", "-c", "user.email=agent@localhost"]
    with locked(ROOT / ".git-commit.lock"):
        subprocess.run(git + ["add", "-A"], capture_output=True)
        subprocess.run(git + ["commit", "-qm", f"turn {sid} {datetime.datetime.now():%Y-%m-%d %H:%M:%S}"],
                       capture_output=True)  # fails harmlessly when nothing changed


def deliver(text):
    r = subprocess.run([sys.executable, HERE / "tg.py", "send"], input=text, text=True,
                       capture_output=True, timeout=120)
    if r.returncode:
        log.error("telegram delivery failed: %s", r.stderr.strip()[-500:])


def main():
    ap = argparse.ArgumentParser(prog="agent", description="minimal bash-only personal agent")
    ap.add_argument("-s", "--session", default="main")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--deliver", action="store_true", help="also send the reply to Telegram")
    g.add_argument("--no-deliver", action="store_true", help="never send the reply to Telegram")
    ap.add_argument("--new", action="store_true", help="archive the session transcript first")
    ap.add_argument("--image", action="append", default=[], metavar="FILE", help="attach an image (repeatable)")
    ap.add_argument("--queued", action="store_true", help="add no message; run what is already queued")
    ap.add_argument("message", nargs="*")
    a = ap.parse_args()
    sid = a.session
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", sid):
        ap.error(f"invalid session id {sid!r}")
    message = " ".join(a.message).strip()
    if not message and not a.queued and not sys.stdin.isatty():
        message = sys.stdin.read().strip()
    if not (message or a.new or a.queued):
        ap.error("no message given")

    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    WORKSPACE.mkdir(exist_ok=True)
    logging.basicConfig(filename=ROOT / "logs" / "agent.log", level=logging.INFO,
                        format=f"%(asctime)s %(levelname)s [{sid}] %(message)s")
    send = a.deliver or (not a.no_deliver and not sys.stdout.isatty())
    lock = SESSIONS / f"{sid}.lock"
    try:
        cfg = load_config()
        if a.new:
            with locked(lock):
                archive(sid)
            log.info("session reset")
            if not message:
                print(f"session {sid} reset")
                return 0
        if message:
            enqueue(sid, message, a.image)  # a turn already running in this session will pick it up
        with locked(lock):
            if not (msg := drain(sid)):
                log.info("nothing queued: the running turn already took it")
                return 0
            log.info("turn start: %s", text_of(msg)[:200].replace("\n", "\\n"))
            msgs = load(sid)
            append(sid, msgs, msg)
            text = run_turn(cfg, sid, msgs, text_of(msg), cfg["limits"]["max_steps"]) or "(empty reply)"
            log.info("turn done (%d chars)", len(text))
    except Exception as e:
        log.exception("turn failed")
        print(f"agent: error: {e}", file=sys.stderr)
        if send:
            deliver(f"[agent error in session {sid}] {e}")
        return 1
    finally:
        commit(sid)
    print(text)
    if send and text != "SILENT":
        deliver(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
