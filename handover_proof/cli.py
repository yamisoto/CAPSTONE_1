from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .check import FAIL, INCOMPLETE, PASS, check
from .model import Manifest
from .report import render
from .sandbox import SandboxError


def _load(path):
    return json.loads(Path(path).read_text())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="handover-proof")
    parser.add_argument("workflow", help="exported n8n workflow being handed over")
    parser.add_argument("--with", dest="extra", nargs="*", default=[],
                        help="other workflows included in the handover")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--secrets", help="client logins, keyed by n8n credential id")
    parser.add_argument("--builder-secrets", help="also run once with the builder's logins")
    parser.add_argument("--map-only", action="store_true", help="skip the sandbox run")
    parser.add_argument("--out", help="write the report here")
    args = parser.parse_args(argv)
    workflows = [_load(p) for p in [args.workflow, *args.extra]]
    try:
        report = check(workflows, _load(args.secrets) if args.secrets else {},
                       Manifest.from_dict(_load(args.manifest)),
                       builder_secrets=_load(args.builder_secrets) if args.builder_secrets else None,
                       dry=args.map_only)
    except SandboxError as exc:
        print(f"The sandbox broke, so there is no verdict: {exc}", file=sys.stderr)
        return 3
    text = render(report, workflows[0].get("name", "workflow"))
    if args.out:
        Path(args.out).write_text(text)
    print(text)
    return {PASS: 0, FAIL: 1, INCOMPLETE: 2}[report.verdict]


if __name__ == "__main__":
    sys.exit(main())
