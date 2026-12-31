#!/usr/bin/env bash
# Check that the scitrace skill can run. Prints presence and key names, never values.
#   bash env_check.sh [checkout-root]      default: $SCITRACE_HOME, then ~/projects/github/SciTRACE
set -u
ROOT="${1:-${SCITRACE_HOME:-$HOME/projects/github/SciTRACE}}"
say() { printf '%-28s %s\n' "$1" "$2"; }

if [ ! -f "$ROOT/scitrace.toml" ]; then
  say "checkout root" "NOT FOUND: $ROOT has no scitrace.toml (set SCITRACE_HOME or clone the repository)"; exit 1
fi
say "checkout root" "$ROOT"

if command -v uv >/dev/null 2>&1; then say "uv" "found ($(uv --version 2>/dev/null))"; else say "uv" "MISSING: install uv (https://docs.astral.sh/uv/)"; exit 1; fi

cd "$ROOT" || exit 1
ver=$(uv run scitrace version 2>/dev/null | tail -1)
if [ -n "$ver" ]; then say "scitrace package" "importable, version $ver"; else say "scitrace package" "FAILED: 'uv run scitrace version' did not run; try 'uv sync'"; exit 1; fi

if [ -f .env ]; then
  keys=$(grep -E '^[A-Z_]+=' .env | cut -d= -f1 | tr '\n' ' ')
  say ".env" "present; keys: $keys"
else
  say ".env" "absent: PubMed route runs without an NCBI key (3 requests/s); optional"
fi

for host in api.crossref.org api.openalex.org eutils.ncbi.nlm.nih.gov www.ebi.ac.uk; do
  code=$(curl -s -o /dev/null -m 8 -w '%{http_code}' "https://$host/" 2>/dev/null || echo 000)
  case "$code" in
    000) say "network $host" "unreachable (citation route will be marked unavailable)";;
    5*)  say "network $host" "HTTP $code (service trouble; the run continues)";;
    *)   say "network $host" "reachable";;
  esac
done

say "response cache" "$( [ -d audit/cache ] && echo "audit/cache present ($(find audit/cache -type f | wc -l | tr -d ' ') files)" || echo "audit/cache not yet created")"
say "reasoning stages" "performed in this Claude Code session (references/session-pipeline.md)"
exit 0
