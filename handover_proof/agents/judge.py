"""Decides whether a change works. The model reads the answer but can't change it."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .. import check as handover
from ..model import BUILDER, MISSING, UNKNOWN, Manifest
from ..sandbox import SandboxError
from .config import AgentConfig
from .workspace import Workspace

FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (.+)$", re.M)
PLACE = re.compile(r"^([\w./-]+\.\w+):(\d+): (\w+(?:Error|Exception|Failed)?)", re.M)


@dataclass
class Verdict:
    ok: bool
    summary: str


def read_failures(output: str) -> str:
    """The useful part of a pytest run: what failed, where, and the last lines."""
    rows = [f"Failed: {x}" for x in FAILED_LINE.findall(output)[:15]]
    rows += [f"At {file}:{line} {kind}" for file, line, kind in PLACE.findall(output)[:15]]
    return "\n".join([*rows, "Last lines:", *output.strip().splitlines()[-15:]])


def run_suite(space: Workspace, config: AgentConfig, needs_tests: bool) -> Verdict:
    done = space.execute(config.test_command, timeout=600)
    if "pytest" in config.test_command and done.exit_code == 5:
        return Verdict(not needs_tests, "There are no tests to run")
    last = (done.output.strip().splitlines() or [""])[-1]
    if done.exit_code == 0:
        return Verdict(True, f"Tests passed: {last}")
    return Verdict(False, f"Tests failed\n{read_failures(done.output)}")


def _hide(text: str, secrets) -> str:
    if isinstance(secrets, dict):
        for value in secrets.values():
            text = _hide(text, value)
    elif isinstance(secrets, list):
        for value in secrets:
            text = _hide(text, value)
    elif isinstance(secrets, str) and len(secrets) >= 6:
        text = text.replace(secrets, "[hidden]")
    return text


def run_handover(space: Workspace, config: AgentConfig, endpoints=None) -> Verdict | None:
    target = config.handover
    if not target:
        return None
    files = space.current()
    try:
        flows = [json.loads(files[name]) for name in (target.workflow, *target.extra)]
    except (KeyError, ValueError) as exc:
        return Verdict(False, f"Handover check: a workflow file is missing or isn't valid JSON ({exc})")
    # The manifest says who owns what, so it is read from the original and never from the agents' copy.
    manifest = Manifest.from_dict(json.loads(space.original[target.manifest]))
    path = target.secrets and Path(target.secrets).expanduser()
    secrets = json.loads(path.read_text()) if path else {}
    try:
        report = handover.check(flows, secrets, manifest, endpoints, dry=not target.full_run)
    except SandboxError as exc:
        raise RuntimeError(f"The handover sandbox broke, so nothing was proven: {exc}") from exc
    tied = [d for d in report.dependencies if d.owner in (BUILDER, MISSING)]
    unsure = [d for d in report.dependencies if d.owner == UNKNOWN]
    ok = report.verdict == handover.PASS if target.full_run else not tied
    kind = "full run" if target.full_run else "ownership only, the workflow was not run"
    rows = [f"Handover check ({kind}): {'passed' if ok else 'failed'}"]
    rows += [f"- {d.owner}: {d.kind} {d.name}. {d.evidence}. Used in {'; '.join(d.where)}"
             for d in [*tied, *unsure][:20]]
    if report.client_run.status == "error":
        rows.append(f"- Run stopped at {report.client_run.failed_node}: {report.client_run.error}")
    rows += [f"- Never happened: {x}" for x in report.client_run.unmet]
    return Verdict(ok, _hide("\n".join(rows), secrets))


def judge(space: Workspace, config: AgentConfig, needs_tests: bool, endpoints=None) -> Verdict:
    parts = [run_suite(space, config, needs_tests)]
    if ownership := run_handover(space, config, endpoints):
        parts.append(ownership)
    gone = [n for n, d in space.changes().items() if d is None and "test" in n.lower()]
    note = [f"Note: this change deletes test files: {', '.join(gone)}"] if gone else []
    return Verdict(all(p.ok for p in parts), "\n".join([*(p.summary for p in parts), *note]))
