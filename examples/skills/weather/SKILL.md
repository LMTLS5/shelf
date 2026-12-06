---
name: weather
description: Current weather and short forecast for any city via wttr.in (no API key). Use for any weather question.
---
# Weather

```bash
curl -s 'https://wttr.in/Bengaluru?format=3'                       # one line: "Bengaluru: +24°C"
curl -s 'https://wttr.in/Bengaluru?format=%C+%t+feels+%f+wind+%w+humidity+%h'
curl -s 'https://wttr.in/Bengaluru?format=j1' | jq '.weather[0:2][] | {date, maxtempC, mintempC}'
```
Replace spaces in city names with `+`. If wttr.in is slow or down, say so. Don't guess.
