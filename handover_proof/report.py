"""Client-readable Markdown report."""
from __future__ import annotations

from .check import FAIL, INCOMPLETE, PASS, Report
from .model import BUILDER, CLIENT, DECLARED, MISSING, UNKNOWN, RunResult

HEADLINE = {
    PASS: "This workflow ran on the client's access alone.",
    FAIL: "This workflow is not ready to hand over.",
    INCOMPLETE: "Nothing failed, but some ownership could not be shown.",
}
GROUPS = [(BUILDER, "Still tied to the builder"), (MISSING, "Not handed over"),
          (UNKNOWN, "Could not be checked"), (DECLARED, "Taken on the client's word"),
          (CLIENT, "Belongs to the client or within their reach")]
KINDS = {"login": "Login", "google_app": "Google app", "host": "Web address", "sheet": "Google Sheet",
         "slack_channel": "Slack channel", "workflow": "Linked workflow", "env": "Setting",
         "email": "Email address", "secret": "Pasted key", "node": "Node type"}


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _run(label: str, result: RunResult) -> str:
    if result.status == "not_run":
        return f"**{label}:** not run"
    if result.status == "error":
        return f"**{label}:** failed at \"{_cell(result.failed_node)}\". {_cell(result.error)}"
    if result.unmet:
        return (f"**{label}:** finished without an error, but these never succeeded: "
                + _cell("; ".join(result.unmet)))
    return f"**{label}:** finished, {len(result.requests)} outside requests, all mocked"


def render(report: Report, title: str) -> str:
    lines = [f"# Handover report: {title}", "", f"**{report.verdict}.** {HEADLINE[report.verdict]}",
             "", "## Test runs", ""]
    if report.builder_run:
        lines += [_run("With the builder's access", report.builder_run), ""]
    lines += [_run("With the client's access only", report.client_run), ""]
    for owner, heading in GROUPS:
        items = [d for d in report.dependencies if d.owner == owner]
        if items:
            lines += [f"## {heading}", "", "| What | Name | Why | Used in |", "|---|---|---|---|"]
            lines += [f"| {KINDS[d.kind]} | {_cell(d.name)} | {_cell(d.evidence)} "
                      f"| {_cell('; '.join(d.where))} |" for d in items]
            lines.append("")
    lines += ["## Not tested", ""] + [f"- {item}" for item in report.not_tested]
    return "\n".join(lines) + "\n"
