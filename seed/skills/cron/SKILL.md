---
name: cron
description: Recurring jobs and heartbeats with cron. ~/.agent/crontab is the git-tracked master copy. Read before adding, changing or removing a recurring job.
---
Edit `~/.agent/crontab`, then install it with `crontab ~/.agent/crontab`. Never edit the live crontab. If `diff <(crontab -l) ~/.agent/crontab` shows changes you didn't make, ask the owner before overwriting them.

Put a `# name: purpose` line above each entry, so you can remove it with `sed -i '/^# name:/,+1d'`.
```
# disk-check: daily 09:00, alert only if a disk is over 80% full
0 9 * * * $HOME/bin/agent -s hb-disk-check 'Run df -h. If any filesystem is over 80\% full, say which; otherwise reply SILENT.' >/dev/null 2>&1
```
- The crontab also holds the owner's own jobs. Leave them alone unless asked.
- Call the agent as `$HOME/bin/agent`, because cron's PATH doesn't include ~/bin. Escape `%` as `\%`.
- Give each heartbeat its own session (`hb-NAME`), so it stays out of real conversations.
