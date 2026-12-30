"""Real n8n in Docker."""
import shutil

import pytest
from conftest import google_sign_in
from scenarios import MANIFEST, chain, edit, lead_intake, node, scheduled, with_google_sign_in

from handover_proof.check import FAIL, PASS, check
from handover_proof.model import Manifest

pytestmark = pytest.mark.skipif(not shutil.which("docker"), reason="needs Docker")


@pytest.fixture
def proof(endpoints, logins):
    def go(flow, client=None, baseline=False, **changes):
        return check([flow], logins["client"] if client is None else client,
                     Manifest.from_dict({**MANIFEST, **changes}), endpoints,
                     builder_secrets=logins["builder"] if baseline else None)
    return go


def test_clean_webhook_workflow_passes(proof):
    report = proof(lead_intake())
    assert report.client_run.ok, report.client_run
    assert report.verdict == PASS


def test_clean_scheduled_workflow_passes(proof):
    report = proof(scheduled(), expect_requests=[{"host": "crm.acme.example", "path": "/sync"}])
    assert report.verdict == PASS, report


def test_builder_slack_login_works_for_builder_then_fails_for_client(proof, logins):
    handed_over = {"goog1": logins["client"]["goog1"], "slack1": logins["builder"]["slack1"]}
    report = proof(lead_intake(), handed_over, baseline=True)
    assert report.builder_run.ok, report.builder_run
    assert report.client_run.status == "error"
    assert report.client_run.failed_node == "Tell sales"
    assert report.verdict == FAIL


def test_builder_sheet_fails_for_client(proof):
    flow = edit(lead_intake(), "Read owners",
                documentId={"__rl": True, "mode": "id", "value": "sheet-builder"})
    report = proof(flow)
    assert (report.client_run.status, report.client_run.failed_node) == ("error", "Read owners")


def test_builder_server_is_gone(proof):
    flow = edit(lead_intake(), "Save to CRM", url="https://relay.buildco.example/leads")
    report = proof(flow)
    assert (report.client_run.status, report.client_run.failed_node) == ("error", "Save to CRM")


def test_green_run_that_did_nothing_fails(proof):
    flow = lead_intake()
    flow["connections"].pop("Read owners")
    report = proof(flow)
    assert report.client_run.status == "success"
    assert report.client_run.unmet and report.verdict == FAIL


def test_google_sign_in_runs_and_passes(proof, logins):
    client = {**logins["client"], "goog1": google_sign_in("client")}
    report = proof(with_google_sign_in(lead_intake()), client, client_google_project_numbers=["111"])
    assert report.verdict == PASS, report


def answering(value):
    """Webhook version 2 puts the caller's fields under body. Reading them from the top level is a common slip."""
    flow = lead_intake()
    flow["nodes"] = [flow["nodes"][0], node("Answer", "respondToWebhook", 1.1, {
        "respondWith": "text", "responseBody": value, "options": {}})]
    flow["nodes"][0]["parameters"]["responseMode"] = "responseNode"
    flow["connections"] = chain("Lead form", "Answer")
    flow.pop("id")          # shared exports often have none
    return flow


@pytest.mark.parametrize("value,verdict", [("=Hello {{ $json.body.name }}", PASS), ("=Hello {{ $json.name }}", FAIL)])
def test_webhook_answer_is_checked(proof, value, verdict):
    report = proof(answering(value), expect_requests=[], expect_response={"status": 200, "body_contains": "Hello Dana"})
    assert report.client_run.status == "success" and report.verdict == verdict, report.client_run


def test_setting_that_was_handed_over_works(proof):
    flow = edit(lead_intake(), "Save to CRM", jsonBody="={{ JSON.stringify({ name: 'Dana', key: $env.CRM_KEY }) }}")
    report = proof(flow, env={"CRM_KEY": "client-key"}, expect_requests=[
        {"host": "crm.acme.example", "body_contains": "client-key"}])
    assert report.verdict == PASS, report.client_run
    assert any("N8N_BLOCK_ENV_ACCESS_IN_NODE" in line for line in report.not_tested)
