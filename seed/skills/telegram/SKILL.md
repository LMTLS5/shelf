---
name: telegram
description: Message the owner on Telegram right now, unprompted (progress updates, alerts), or send them files, images and charts.
---
```bash
tg.py send "text"      # or: cmd | tg.py send
tg.py send-file ~/workspace/chart.png "NVDA, 6 months"   # images show inline; other files as documents
```
To show the owner a chart, image or file, send it this way rather than serving it over HTTP.
Format it like your replies (Telegram HTML). Don't repeat the message in your final reply, because that reply is also delivered when the turn wasn't started from a terminal. The owner's own messages reach you in session `tg`.
