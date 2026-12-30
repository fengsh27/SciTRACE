#!/usr/bin/env bash
# Check that SciTRACE can run from a repository root. Prints presence, never values.
#   bash env_check.sh [repo-root]      default: $SCITRACE_HOME, then ~/projects/github/SciTRACE
set -u
ROOT="${1:-${SCITRACE_HOME:-$HOME/projects/github/SciTRACE}}"
ok=0; warn=0
say() { printf '%-28s %s\n' "$1" "$2"; }

if [ ! -f "$ROOT/scitrace.toml" ]; then
  say "repo root" "NOT FOUND: $ROOT has no scitrace.toml"; exit 1
fi
say "repo root" "$ROOT"

if command -v uv >/dev/null 2>&1; then say "uv" "found ($(uv --version 2>/dev/null))"; else say "uv" "MISSING: install uv (https://docs.astral.sh/uv/)"; exit 1; fi

cd "$ROOT" || exit 1
ver=$(uv run scitrace version 2>/dev/null | tail -1)
if [ -n "$ver" ]; then say "scitrace" "importable, version $ver"; else say "scitrace" "FAILED: 'uv run scitrace version' did not run; try 'uv sync'"; exit 1; fi

for f in .env.claude .env .env.scitrace; do
  if [ -f "$f" ]; then
    keys=$(grep -E '^[A-Z_]+=' "$f" | cut -d= -f1 | tr '\n' ' ')
    say "$f" "present; keys: $keys"
  else
    case "$f" in
      .env.claude) say "$f" "MISSING: LLM stages unavailable; use --no-llm"; warn=1;;
      .env)        say "$f" "missing: PubMed route runs without an NCBI key (3 requests/s)";;
      *)           say "$f" "absent (optional)";;
    esac
  fi
done

if [ -f .env.claude ]; then
  probe=$(uv run scitrace llm-probe --json 2>/dev/null)
  if [ -n "$probe" ]; then
    proto=$(printf '%s' "$probe" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("protocol") or "none", d.get("model",""), "reachable" if d.get("reachable") else "unreachable")' 2>/dev/null)
    say "LLM gateway" "$proto"
    case "$proto" in none*|*unreachable*) warn=1;; esac
  else
    say "LLM gateway" "probe failed; run 'uv run scitrace llm-probe' for details"; warn=1
  fi
fi

say "response cache" "$( [ -d audit/cache ] && echo "audit/cache present ($(find audit/cache -type f | wc -l | tr -d ' ') files)" || echo "audit/cache not yet created")"
say "audits here" "$(ls -d audit/*/ 2>/dev/null | grep -v cache | xargs -n1 basename 2>/dev/null | tr '\n' ' ')"

if [ "$warn" = 1 ]; then echo; echo "Deterministic runs (--no-llm) are possible; LLM stages need a reachable gateway."; fi
exit 0
