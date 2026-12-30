"""Twelve handovers in real n8n: four clean, eight with something of the builder's left in.

Each one also runs with the builder's access, because that is the test most builders do before handing over.
"""
import shutil

import pytest
from scenarios import MANIFEST, alert_flow, chain, edit, lead_intake, node, scheduled

from handover_proof.check import FAIL, INCOMPLETE, PASS, check
from handover_proof.model import BUILDER, MISSING, UNKNOWN, Manifest

pytestmark = pytest.mark.skipif(not shutil.which("docker"), reason="needs Docker")
CRM = {"host": "crm.acme.example"}
SLACK = {"host": "slack.com", "path": "chat.postMessage"}


def webhook(path, **params):
    return node("Start", "webhook", 2, {"httpMethod": "POST", "path": path, "options": {}, **params})


def http(name, url, **params):
    return node(name, "httpRequest", 4.2, {"method": "POST", "url": url, "options": {}, **params})


def slack(name, text, channel="C0ACME", login="slack1"):
    return node(name, "slack", 2.2, {
        "select": "channel", "channelId": {"__rl": True, "mode": "id", "value": channel},
        "text": text, "otherOptions": {}}, {"slackApi": {"id": login, "name": "Slack"}})


def flow(name, *nodes, **settings):
    return {"id": name.replace(" ", "").lower()[:16].ljust(16, "0"), "name": name,
            "settings": {"executionOrder": "v1", **settings}, "nodes": list(nodes),
            "connections": chain(*(n["name"] for n in nodes))}


def order_router():
    big = {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
           "combinator": "and", "conditions": [{
               "id": "c1", "leftValue": "={{ $json.body.total }}", "rightValue": 100,
               "operator": {"type": "number", "operation": "gt"}}]}
    out = flow("Order router", webhook("orders", responseMode="responseNode"),
               node("Big order?", "if", 2.2, {"conditions": big, "options": {}}),
               slack("Tell sales", "=Big order from {{ $json.body.name }}"),
               node("Answer", "respondToWebhook", 1.1, {
                   "respondWith": "text", "responseBody": "received", "options": {}}))
    return out


def sub_flow():
    return flow("Create invoice", node("Called", "executeWorkflowTrigger", 1, {}),
                http("Save invoice", "https://crm.acme.example/invoices"))


def invoices():
    return flow("Invoice request", webhook("invoice"),
                node("Make invoice", "executeWorkflow", 1.1, {
                    "workflowId": {"__rl": True, "mode": "id", "value": sub_flow()["id"]}, "options": {}}))


def relay():
    """The step is allowed to fail, so the run stays green when the builder's server goes away."""
    step = http("Enrich", "https://relay.buildco.example/enrich")
    step["onError"] = "continueRegularOutput"
    return flow("Contact sync", webhook("contact"), step, http("Save", "https://crm.acme.example/contacts"))


def weekly_report():
    report = scheduled()
    sheet = edit(lead_intake(), "Read owners",
                 documentId={"__rl": True, "mode": "id", "value": "sheet-builder"})["nodes"][2]
    return {**report, "name": "Weekly report", "nodes": [report["nodes"][0], sheet, report["nodes"][1]],
            "connections": chain("Every night", "Read owners", "Ping CRM")}


# name, workflows, changed manifest keys, verdict wanted, owner and part of the name the report must give
CASES = [
    ("clean lead intake", [lead_intake()], {}, PASS, None),
    ("clean nightly sync", [scheduled()], {"expect_requests": [CRM]}, PASS, None),
    ("clean order router", [order_router()], {
        "sample_input": {"name": "Dana", "total": 250}, "expect_requests": [SLACK],
        "expect_response": {"status": 200, "body_contains": "received"}}, PASS, None),
    ("clean linked workflow", [invoices(), sub_flow()], {"expect_requests": [CRM]}, PASS, None),
    ("builder's Slack login", [flow("Support alert", webhook("support"), slack("Alert", "New ticket"))],
     {"expect_requests": [SLACK]}, FAIL, (BUILDER, "Slack")),
    ("builder's Google Sheet", [weekly_report()], {"expect_requests": [CRM]}, FAIL, (BUILDER, "sheet-builder")),
    ("builder's server, failure hidden", [relay()], {"expect_requests": [CRM]}, FAIL,
     (BUILDER, "relay.buildco.example")),
    ("failure alerts go to the builder", [
        {**lead_intake(), "settings": {"executionOrder": "v1", "errorWorkflow": "alerts0000000001"}},
        alert_flow(channel="C0BUILD")], {}, FAIL, (BUILDER, "C0BUILD")),
    ("linked workflow left behind", [invoices()], {"expect_requests": [CRM]}, FAIL,
     (MISSING, sub_flow()["id"])),
    ("setting left on the builder's n8n", [flow("Score lead", webhook("score"), http(
        "Score", "https://crm.acme.example/score", sendHeaders=True, headerParameters={
            "parameters": [{"name": "x-key", "value": "={{ $env.SCORE_KEY }}"}]}))],
     {"expect_requests": [CRM]}, FAIL, (MISSING, "SCORE_KEY")),
    ("builder's address put together while running", [flow("Regional push", webhook("region"), http(
        "Push", "={{ 'https://' + ['eu', 'buildco', 'example'].join('.') + '/push' }}"))],
     {"expect_requests": [{"host": "eu.buildco.example"}]}, FAIL, (UNKNOWN, "join")),
    ("builder's private email in an alert", [flow("Stock alert", webhook("stock"), slack(
        "Alert", "Stock is low. Questions: sam.builds@gmail.com"))],
     {"expect_requests": [SLACK]}, INCOMPLETE, (UNKNOWN, "sam.builds@gmail.com")),
]


@pytest.mark.parametrize("name,flows,changes,verdict,culprit", CASES, ids=[c[0] for c in CASES])
def test_handover(name, flows, changes, verdict, culprit, endpoints, logins):
    client = dict(logins["client"])
    if name == "builder's Slack login":
        client["slack1"] = logins["builder"]["slack1"]
    report = check(flows, client, Manifest.from_dict({**MANIFEST, **changes}), endpoints,
                   builder_secrets=logins["builder"] if culprit else None)
    found = [(d.owner, d.name) for d in report.dependencies if d.owner in (BUILDER, MISSING, UNKNOWN)]
    print(f"RESULT|{name}|{report.verdict}|client {report.client_run.status} {report.client_run.unmet}"
          f"|builder {report.builder_run and (report.builder_run.status, report.builder_run.error, report.builder_run.unmet)}|{found}")
    assert report.verdict == verdict, (found, report.client_run)
    if culprit:
        assert any(o == culprit[0] and culprit[1] in n for o, n in found), found
    else:
        assert not found
