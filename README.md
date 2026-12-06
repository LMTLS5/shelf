# shelf

**bash + SKILL.md is all you need.**

A personal agent whose core is only about 350 lines of Python. It has one tool, `bash`. Every other capability is from SKILLS.md.

## The idea

The agent is a CLI that runs one turn and exits:

```bash
agent -s SESSION "message"
```

The agent can run bash, so it can call itself. That means everything an always-on agent framework usually builds in is just a skill that teaches the agent to use ordinary Unix tools to wake itself up:

| Feature | How |
|---|---|
| reminders | `at` + `agent -s ...` |
| heartbeats, recurring jobs | `cron` + `agent -s ...` |
| background work | `(job; agent -s $AGENT_SESSION "done") &` |
| memory | markdown files |
| new abilities | the agent writes a new `SKILL.md` |
| undo | `~/.agent` is a git repo, committed after every turn |

That means we can achieve almost if not all capability of Hermes like always on agents but with very small readable understandable codebase. 

## Architecture

```
Telegram ──> tg.py ──┐
cron / at / jobs ────┼──> agent.py -s SESSION "msg"
terminal ────────────┘      LLM <-> bash loop, then the reply goes back to Telegram
```

- `agent.py`: the loop. Works with any OpenAI-compatible API. Each session's conversation is a JSONL file, and long ones are summarized when the context fills up. Messages that arrive mid-turn are added after the current tool call.
- `tg.py`: the Telegram bridge, and the only long-running process.
- `~/.agent/`: `SYSTEM.md`, `memory.md`, `skills/` (skills follow [agentskills.io](https://agentskills.io) format do you can install any skill from there), `config.toml`.

The agent runs as your user, with full access to your files. Treat it like giving someone your shell. 

## Install

Debian/Ubuntu. You need an OpenAI-compatible model endpoint and a Telegram bot token from [@BotFather](https://t.me/BotFather).

```bash
curl -fsSL https://raw.githubusercontent.com/LMTLS5/shelf/main/install.sh | bash
```

It asks for the model and token, finds your chat ID when you message the bot, and starts the bridge. Run the same command again to update.
