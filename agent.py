#!/usr/bin/env python3
"""agent: a minimal personal agent. One bash tool, one loop, skills as markdown files.

usage: agent [-s SESSION] [--deliver | --no-deliver] [--new] [--image FILE] [--] "message"
       echo "message" | agent -s SESSION
       agent -s SESSION --queued     # only run what is already queued (used by tg.py)

Messages are queued per session. If a turn is already running there, it picks the message up after
its current tool call (and this process exits silently); otherwise this process runs the turn.
"""
import argparse, base64, contextlib, datetime, fcntl, json, logging, mimetypes, os, re, signal
import socket, subprocess, sys, tempfile, time, tomllib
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
    "model": {"base_url": "http://localhost:8000/v1", "model": "", "api_key": "", "context_window": 128000,
              "timeout": 300},
    "limits": {"max_steps": 50, "max_output_chars": 16000, "bash_timeout_default": 120, "compact_at": 0.8,
               "keep_recent_tokens": 10000},
}

BASH_TOOL = {"type": "function", "function": {
    "name": "bash",
    "description": "Run a bash command on this machine as the owner's user. cwd is ~/workspace. "
                   "Use cat/sed/heredocs for files. Append & and redirect output for long jobs.",
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"},
        "timeout": {"type": "integer", "description": "seconds, default 120, max 1800"}},
        "required": ["command"]}}}

# Compaction prompts and method from pi (https://github.com/earendil-works/pi, MIT).
SUMMARY_SYSTEM = (
    "You are a context summarization assistant. Your task is to read a conversation between a user and an AI "
    "assistant, then produce a structured summary following the exact format specified.\n\n"
    "Do NOT continue the conversation. Do NOT respond to any questions in the conversation. "
    "ONLY output the structured summary.")

SUMMARY_FORMAT = """Use this EXACT format:

## Goal
[What is the user trying to accomplish? Can be multiple items if the session covers different tasks.]

## Constraints & Preferences
- [Any constraints, preferences, or requirements mentioned by user]
- [Or "(none)" if none were mentioned]

## Progress
### Done
- [x] [Completed tasks/changes]

### In Progress
- [ ] [Current work]

### Blocked
- [Issues preventing progress, if any]

## Key Decisions
- **[Decision]**: [Brief rationale]

## Next Steps
1. [Ordered list of what should happen next]

## Critical Context
- [Any data, examples, or references needed to continue]
- [Or "(none)" if not applicable]

Keep each section concise. Preserve exact file paths, function names, and error messages."""

SUMMARY_PROMPT = ("The messages above are a conversation to summarize. Create a structured context checkpoint "
                  "summary that another LLM will use to continue the work.\n\n" + SUMMARY_FORMAT)

UPDATE_PROMPT = """The messages above are NEW conversation messages to incorporate into the existing summary provided in <previous-summary> tags.

Update the existing structured summary with new information. RULES:
- PRESERVE all existing information from the previous summary
- ADD new progress, decisions, and context from the new messages
- UPDATE the Progress section: move items from "In Progress" to "Done" when completed
- UPDATE "Next Steps" based on what was accomplished
- PRESERVE exact file paths, function names, and error messages
- If something is no longer relevant, you may remove it

""" + SUMMARY_FORMAT

SUMMARY_PREFIX = "The conversation history before this point was compacted into the following summary:\n\n<summary>\n"
SUMMARY_SUFFIX = "\n</summary>"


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
            "messages": [{"role": "system", "content": system}] +  # "tokens" is ours, not the API's
                        [{k: v for k, v in inline_images(x).items() if k != "tokens"} for x in messages]}
    if tools:
        body["tools"] = [BASH_TOOL]
    headers = {"Authorization": f"Bearer {m['api_key']}"} if m["api_key"] else {}
    for attempt in range(6):  # ride out a model server that is down, restarting or hung: ~6 minutes of retries
        try:
            r = requests.post(m["base_url"].rstrip("/") + "/chat/completions", json=body, headers=headers,
                              timeout=(10, m["timeout"]))
            if r.status_code not in (429, 500, 502, 503, 504):
                break
            error = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            error = type(e).__name__
        if attempt == 5:
            raise RuntimeError(f"model server not responding ({error}), gave up after retrying")
        log.warning("model server: %s; retrying in %ds", error, min(10 * 2 ** attempt, 120))
        time.sleep(min(10 * 2 ** attempt, 120))
    if r.status_code >= 400 and VISION and "image" in r.text.lower():
        log.warning("model rejected image input; continuing without images")
        VISION = False
        return llm(cfg, system, messages, tools)
    if r.status_code >= 400:
        raise RuntimeError(f"model API HTTP {r.status_code}: {r.text[:500]}")
    data = r.json()
    msg = data["choices"][0]["message"]
    out = {"role": "assistant", "content": msg.get("content") or ""}
    if total := (data.get("usage") or {}).get("total_tokens"):
        out["tokens"] = total  # context size as counted by the API; saved with the transcript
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

def clean(text):
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def context_tokens(system, msgs):
    """Tokens in use: the API's count at the last reply, plus ~4 chars per token for what came after it."""
    last = next((i for i in range(len(msgs) - 1, -1, -1) if "tokens" in msgs[i]), None)
    if last is None:
        return (len(system) + len(json.dumps(msgs))) / 4
    return msgs[last]["tokens"] + len(json.dumps(msgs[last + 1:])) / 4


def serialize(msgs):
    """The conversation as plain text for the summarizer; long tool output is cut."""
    lines = []
    for m in msgs:
        if m["role"] == "tool":
            t = m["content"]
            lines.append("[Tool result]: " + (t[:2000] + f"\n\n[... {len(t) - 2000} more characters truncated]" if len(t) > 2000 else t))
            continue
        if text := clean(text_of(m)):
            lines.append(f"[{m['role'].title()}]: {text}")
        if m.get("tool_calls"):
            lines.append("[Assistant tool calls]: " + "; ".join(
                f"{c['function']['name']}({c['function']['arguments']})" for c in m["tool_calls"]))
    return "\n\n".join(lines)


def compact(cfg, sid, msgs, focus=""):
    """Summarize older messages and keep the recent ones as they are. Returns the new transcript,
    or None if there is nothing old enough to summarize."""
    # Keep at least keep_recent_tokens of recent messages, cutting only before a user message
    # so that tool calls and their results stay together.
    keep = cfg["limits"]["keep_recent_tokens"]
    cut, size = len(msgs), 0
    for i in range(len(msgs) - 1, -1, -1):
        size += len(json.dumps(msgs[i])) / 4
        if msgs[i]["role"] == "user":
            cut = i
            if size >= keep:
                break
    first = msgs[0]["content"] if msgs else ""
    previous = first[len(SUMMARY_PREFIX):-len(SUMMARY_SUFFIX)] if isinstance(first, str) and first.startswith(SUMMARY_PREFIX) else ""
    old = msgs[1 if previous else 0:cut]
    if not old:
        return None
    log.info("compacting %d messages (keeping %d)%s", len(old), len(msgs) - cut, f", focus: {focus}" if focus else "")
    prompt = f"<conversation>\n{serialize(old)}\n</conversation>\n\n"
    if previous:
        prompt += f"<previous-summary>\n{previous}\n</previous-summary>\n\n"
    prompt += (UPDATE_PROMPT if previous else SUMMARY_PROMPT) + (f"\n\nAdditional focus: {focus}" if focus else "")
    summary = clean(llm(cfg, SUMMARY_SYSTEM, [{"role": "user", "content": prompt}], tools=False)["content"])
    archive(sid)
    new = []
    append(sid, new, {"role": "user", "content": SUMMARY_PREFIX + summary + SUMMARY_SUFFIX})
    for m in msgs[cut:]:  # old token counts no longer describe this transcript
        append(sid, new, {k: v for k, v in m.items() if k != "tokens"})
    return new


def run_turn(cfg, sid, msgs, max_steps):
    window = cfg["model"]["context_window"]
    steps = 0
    while True:
        system = system_prompt(sid)
        used = context_tokens(system, msgs)
        if used > cfg["limits"]["compact_at"] * window and (new := compact(cfg, sid, msgs)):
            msgs = new
            notice = (f"Context was at {used / window:.0%} of {window:,} tokens, so older messages were "
                      f"compacted into a summary (now ~{context_tokens(system, msgs) / 1000:.0f}k). /compact does this any time.")
            log.info(notice)
            print(f"agent: {notice}", file=sys.stderr)
            deliver(notice)
        if steps >= max_steps:
            append(sid, msgs, {"role": "user", "content": "[harness] Step limit reached. Give your final answer now, without tools."})
        resp = llm(cfg, system, msgs, tools=steps < max_steps)
        append(sid, msgs, resp)
        steps += 1
        if not resp.get("tool_calls"):
            return clean(resp["content"])
        for call in resp["tool_calls"]:
            append(sid, msgs, {"role": "tool", "tool_call_id": call["id"], "content": exec_call(cfg, sid, call)})
        # Messages that arrived while the tools ran join this turn, with a fresh step budget.
        if new := drain(sid, "[harness] New message(s) arrived while you were working:\n\n"):
            log.info("mid-turn message: %s", text_of(new)[:200].replace("\n", "\\n"))
            append(sid, msgs, new)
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
    ap.add_argument("--compact", nargs="?", const="", metavar="FOCUS", help="compact the session now (optional focus)")
    ap.add_argument("--context", action="store_true", help="show how much of the context window is used")
    ap.add_argument("message", nargs="*")
    a = ap.parse_args()
    sid = a.session
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", sid):
        ap.error(f"invalid session id {sid!r}")
    message = " ".join(a.message).strip()
    if a.context:
        cfg, msgs = load_config(), load(sid)
        used, window, lim = context_tokens(system_prompt(sid), msgs), cfg["model"]["context_window"], cfg["limits"]
        return print(f"Context: {used:,.0f} / {window:,} tokens ({used / window:.0%})\n"
                     f"Auto-compacts at {lim['compact_at']:.0%}, keeping the last {lim['keep_recent_tokens']:,} tokens.\n"
                     f"{len(msgs)} messages in session {sid}.")
    compacting = a.compact is not None
    if not message and not a.queued and not compacting and not sys.stdin.isatty():
        message = sys.stdin.read().strip()
    if not (message or a.new or a.queued or compacting):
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
        if compacting:
            with locked(lock):
                msgs = load(sid)
                system = system_prompt(sid)
                before = context_tokens(system, msgs)
                new = compact(cfg, sid, msgs, a.compact)
            print(f"Compacted: ~{before / 1000:.0f}k → ~{context_tokens(system, new) / 1000:.0f}k tokens." if new
                  else "Nothing to compact yet.")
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
            text = run_turn(cfg, sid, msgs, cfg["limits"]["max_steps"]) or "(empty reply)"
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
