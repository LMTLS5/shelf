#!/usr/bin/env bash
# search.sh "query" [N] [category] [page] -- web search via the local SearXNG only.
# category: general (default), news, it, science, images, videos, files, map
set -euo pipefail
q="${1:?usage: search.sh \"query\" [N] [category] [page]}"; n="${2:-8}"; cat="${3:-general}"; page="${4:-1}"
url="${SEARXNG_URL:-http://localhost:8080}/search"
json=$(curl -sSf --max-time 25 -G "$url" --data-urlencode "q=$q" -d format=json -d "categories=$cat" -d "pageno=$page") ||
  { echo "search.sh: request to $url failed. Is SearXNG running, with json in search.formats (settings.yml)?" >&2; exit 2; }
printf '%s' "$json" |
  jq -r --argjson n "$n" '
    (.answers // [] | map("ANSWER: " + (if type=="object" then (.answer // tostring) else tostring end)) | .[]),
    (.infoboxes // [] | .[:1][] | "INFOBOX: \(.infobox): \((.content // "")[:400])"),
    (.results[:$n] | to_entries[] |
      "\(.key+1). \(.value.title)\n   \(.value.url)\(if .value.publishedDate then "  (\(.value.publishedDate[:10]))" else "" end)\n   \((.value.content // "") | gsub("\\s+"; " ") | .[:300])"),
    (if (.results | length) == 0 then "no results (unresponsive engines: \(.unresponsive_engines // [] | map(.[0]) | join(", ")))" else empty end)'
