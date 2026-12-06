---
name: schedule
description: Wake yourself later, with one-shot reminders (at) and background jobs that message you when they finish. For recurring jobs use the cron skill.
---
Waking up means running `agent -s SESSION "instruction"`. Write the instruction so your future self has everything it needs. Use `$AGENT_SESSION` to come back to this conversation.

```bash
echo "agent -s '$AGENT_SESSION' 'Remind the owner to stretch.' >/dev/null 2>&1" | at now + 30 minutes   # atq, at -c ID, atrm ID
(CMD > ~/workspace/jobs/NAME.log 2>&1; agent -s "$AGENT_SESSION" "job NAME finished, exit $?, log ~/workspace/jobs/NAME.log" >/dev/null 2>&1) &
```
The background form returns immediately. Its callback arrives mid-turn, or starts a new turn if you've finished.
