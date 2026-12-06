---
name: search
description: Web search through the local SearXNG instance. Use for current facts, news, docs, prices, or anything you don't know. Read results with the fetch skill.
compatibility: Needs SearXNG with JSON output enabled (SEARXNG_URL, default http://localhost:8080), plus curl and jq.
---
```bash
~/.agent/skills/search/scripts/search.sh "query" [N=8] [category=general] [page=1]
```
Categories: general, news, it, science, videos, files, map. Operators (`site:`, `"..."`, `-word`) and bangs (`!gh`, `!wp`) work.
Snippets aren't sources. Fetch the best results before answering, and cite their URLs.
