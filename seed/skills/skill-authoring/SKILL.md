---
name: skill-authoring
description: Create or edit a skill (agentskills.io format) to give yourself a new capability.
---
A skill is `~/.agent/skills/<name>/SKILL.md`, optionally with `scripts/`, `references/` and `assets/` folders. Each turn you only see its `name` and `description`, so the description must say what the skill does and when to use it.

```markdown
---
name: weather
description: Current weather and forecast for any city via wttr.in. Use for any weather question.
---
curl -s 'https://wttr.in/Bengaluru?format=3'
```
- `name`: lowercase letters, digits and hyphens, the same as the folder name.
- Test the commands before saving. Refer to scripts by full path.
- Keep secrets in `~/.agent/secrets/<name>` (chmod 600), never in SKILL.md.
- Full spec: https://agentskills.io/specification
