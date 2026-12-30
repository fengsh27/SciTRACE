#!/usr/bin/env python3
"""Read-only audit tools for the verifier step, callable from a shell.

    uv run python tool.py <audit> list_files
    uv run python tool.py <audit> list_sheets file=source_data/x.xlsx
    uv run python tool.py <audit> peek_range file=... sheet="Figure 2G" range=I5:J16
    uv run python tool.py <audit> compare_ranges file1=... sheet1=... range1=... file2=... sheet2=... range2=...
    uv run python tool.py <audit> get_caption fig_id=Fig2
    uv run python tool.py <audit> get_image image_id=...
    uv run python tool.py <audit> compare_panels panel1=... panel2=...
    uv run python tool.py <audit> get_reference index=19
    uv run python tool.py <audit> get_citation_context index=19
    uv run python tool.py <audit> search_text query=retract
    uv run python tool.py <audit> --json '{"file": "...", "sheet": "...", "range": "A1:B2"}' peek_range

Add --log <FINDING_ID> to append the call and its result to <audit>/llm_work/tool_log/<FINDING_ID>.jsonl;
llm_pipeline.py uses that log as the verifier transcript when the response omits one.
Nothing here writes to the bundle; the tools are the same read-only implementations the
gateway verifier uses (scitrace.agents.audit_tools).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _coerce(v: str):
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        return v


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("audit", type=Path)
    ap.add_argument("tool")
    ap.add_argument("kv", nargs="*", help="key=value arguments")
    ap.add_argument("--json", dest="json_args", help="arguments as a JSON object")
    ap.add_argument(
        "--log",
        metavar="FINDING_ID",
        help="append call and result to llm_work/tool_log/<FINDING_ID>.jsonl",
    )
    ap.add_argument("--list", action="store_true", help="list the tools and their arguments")
    a = ap.parse_args()

    from scitrace.agents.audit_tools import TOOL_SPECS, AuditTools

    if a.list or a.tool == "list":
        for t in TOOL_SPECS:
            props = ", ".join(t["input_schema"].get("properties", {}))
            print(f"{t['name']:22s} ({props})  {t['description']}")
        return 0
    args: dict = {}
    if a.json_args:
        args = json.loads(a.json_args)
    for item in a.kv:
        if "=" not in item:
            print(f"bad argument {item!r}; use key=value", file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        args[k] = _coerce(v) if k == "index" else v
    tools = AuditTools(a.audit)
    result = tools.call(a.tool, args)
    print(result)
    if a.log:
        d = a.audit / "llm_work" / "tool_log"
        d.mkdir(parents=True, exist_ok=True)
        with (d / f"{a.log}.jsonl").open("a") as fh:
            fh.write(json.dumps({"tool": a.tool, "args": args, "result": result[:2000]}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
