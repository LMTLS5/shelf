---
name: telegram
description: Message the owner on Telegram right now, unprompted (progress updates, alerts).
---
```bash
tg.py send "text"      # or: cmd | tg.py send
```
Format it like your replies (Telegram HTML). Don't repeat the message in your final reply, because that reply is also delivered when the turn wasn't started from a terminal. The owner's own messages reach you in session `tg`.
