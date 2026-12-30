"""Ties the ownership map and the client-only run together into one verdict."""
from __future__ import annotations

from dataclasses import dataclass

from . import sandbox
from .model import BUILDER, CLIENT, DECLARED, MISSING, UNKNOWN, Dependency, Manifest, RunResult
from .ownership import SERVICE_HOSTS, OwnershipMap
from .probes import Endpoints, Prober

PASS, FAIL, INCOMPLETE = "PASS", "FAIL", "INCOMPLETE"


@dataclass
class Report:
    verdict: str
    dependencies: list[Dependency]
    client_run: RunResult
    builder_run: RunResult | None
    not_tested: list[str]


def _unmet(expected: list[dict], seen: list[dict]) -> list[str]:
    missing = []
    for want in expected:
        hit = any(r["host"] == want["host"] and r["status"] < 400
                  and r["method"] == want.get("method", r["method"])
                  and want.get("path", "") in r["path"]
                  and want.get("body_contains", "") in r["body"] for r in seen)
        if not hit:
            missing.append(f"{want.get('method', 'request')} to {want['host']}{want.get('path', '')}")
    return missing


def _unmet_response(want: dict, got: dict | None) -> list[str]:
    if not want:
        return []
    if got is None:
        return ["an answer to the webhook caller"]
    missing = []
    if "status" in want and got["status"] != want["status"]:
        missing.append(f"webhook answer with status {want['status']}, got {got['status']}")
    if want.get("body_contains", "") not in got["body"]:
        missing.append(f"webhook answer containing {want['body_contains']}")
    return missing


def check(workflows: list[dict], secrets: dict[str, dict], manifest: Manifest,
          endpoints: Endpoints | None = None, builder_secrets: dict[str, dict] | None = None,
          dry: bool = False) -> Report:
    """workflows[0] is the one being handed over. The rest come with it."""
    # Exports and shared templates often leave the id out, and n8n needs one.
    workflows = [w if w.get("id") else {**w, "id": f"handover{i:08d}"} for i, w in enumerate(workflows)]
    expected = bool(manifest.expect_requests or manifest.expect_response)
    deps = OwnershipMap(workflows, secrets, manifest, Prober(manifest, endpoints)).build()

    def reachable(owners):
        hosts = {d.name for d in deps if d.kind == "host" and d.owner in owners and "{" not in d.name}
        for workflow in workflows:
            for node in workflow["nodes"]:
                hosts.update(SERVICE_HOSTS.get(node["type"], []))
        return sorted(h for h in hosts if h)

    def execute(creds, hosts, denied):
        items = [{"id": ref, "name": c["name"], "type": c["type"], "data": c["data"]}
                 for ref, c in creds.items()]
        result = sandbox.run(workflows, items, hosts, denied, manifest.sample_input,
                             manifest.mock_responses, env=manifest.env)
        result.unmet = (_unmet(manifest.expect_requests, result.requests)
                        + _unmet_response(manifest.expect_response, result.response))
        return result

    client_run, builder_run = RunResult("not_run"), None
    if not dry:
        usable = {d.ref for d in deps if d.kind == "login" and d.owner in (CLIENT, DECLARED)}
        client_run = execute({r: c for r, c in secrets.items() if r in usable},
                             reachable({CLIENT, DECLARED}),
                             [d.name for d in deps if d.kind in ("sheet", "slack_channel")
                              and d.owner not in (CLIENT, DECLARED)])
        if builder_secrets is not None:
            builder_run = execute({**secrets, **builder_secrets},
                                  reachable({CLIENT, DECLARED, BUILDER, UNKNOWN}), [])

    owners = {d.owner for d in deps}
    if owners & {BUILDER, MISSING} or client_run.status == "error" or client_run.unmet:
        verdict = FAIL
    elif UNKNOWN in owners or not client_run.ok or not expected:
        verdict = INCOMPLETE
    else:
        verdict = PASS

    not_tested = ["Outside services were mocked, so real delivery was not tested"]
    if not expected:
        not_tested.append("No expected result was given, so we can't say the run did its job")
    if any(n["type"].endswith(".scheduleTrigger") for n in workflows[0]["nodes"]):
        not_tested.append("The workflow was started by hand, so its schedule was not tested")
    if any(w.get("settings", {}).get("errorWorkflow") for w in workflows):
        not_tested.append("The error workflow was checked for ownership but not triggered")
    else:
        not_tested.append("There is no error workflow, so nobody is alerted when a run fails")
    if any(d.kind == "env" and d.owner == DECLARED for d in deps):
        not_tested.append("The workflow reads settings, and n8n 2 blocks that by default. "
                          "The client's n8n needs N8N_BLOCK_ENV_ACCESS_IN_NODE=false")
    return Report(verdict, deps, client_run, builder_run, not_tested)
