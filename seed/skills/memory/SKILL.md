---
name: memory
description: Remember things across sessions. Read before saving, updating or deleting a memory.
---
`~/.agent/memory.md` is the index, shown every turn, with one line per memory: `- [topic](memory/topic.md): summary`. Details go in `~/.agent/memory/<topic>.md`.

- Save durable things: preferences, people, decisions, how this machine is set up, lessons from mistakes. Don't save chatter, secrets, or anything a command can tell you.
- Grep first and update an existing memory rather than adding a duplicate. Delete wrong memories along with their index line.
- Keep the index under ~50 lines. Merge topics when it grows.
