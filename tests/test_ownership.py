"""Ownership map only. No Docker needed."""
import pytest
from conftest import google_sign_in
from scenarios import MANIFEST, alert_flow, edit, lead_intake, node, scheduled, with_google_sign_in

from handover_proof.check import FAIL, INCOMPLETE, check
from handover_proof.model import BUILDER, CLIENT, DECLARED, MISSING, UNKNOWN, Manifest
from handover_proof.report import render


def owners(report, kind):
    return {d.name: d.owner for d in report.dependencies if d.kind == kind}


@pytest.fixture
def mapped(endpoints, logins):
    def go(flows, secrets=None, **changes):
        flows = flows if isinstance(flows, list) else [flows]
        return check(flows, logins["client"] if secrets is None else secrets,
                     Manifest.from_dict({**MANIFEST, **changes}), endpoints, dry=True)
    return go


def test_clean_workflow_is_all_client(mapped):
    assert {d.owner for d in mapped(lead_intake()).dependencies} == {CLIENT}


def test_map_alone_never_passes(mapped):
    assert mapped(lead_intake()).verdict == INCOMPLETE


def test_builder_logins(mapped, logins):
    report = mapped(lead_intake(), logins["builder"])
    assert owners(report, "login") == {"Slack": BUILDER, "Google": BUILDER}
    assert report.verdict == FAIL


def test_login_not_supplied(mapped):
    assert owners(mapped(lead_intake(), {}), "login") == {"Slack": MISSING, "Google": MISSING}


def test_revoked_login(mapped, logins):
    dead = {**logins["client"], "slack1": {"name": "Slack", "type": "slackApi",
                                           "data": {"accessToken": "revoked"}}}
    assert owners(mapped(lead_intake(), dead), "login")["Slack"] == MISSING


def test_sheet_and_channel_out_of_reach(mapped):
    flow = edit(lead_intake(), "Read owners", documentId={"__rl": True, "mode": "url",
                "value": "https://docs.google.com/spreadsheets/d/sheet-builder/edit"})
    flow = edit(flow, "Tell sales", channelId={"__rl": True, "mode": "id", "value": "C0BUILD"})
    report = mapped(flow)
    assert owners(report, "sheet") == {"sheet-builder": BUILDER}
    assert owners(report, "slack_channel") == {"C0BUILD": BUILDER}


@pytest.mark.parametrize("url,owner", [
    ("https://hooks.buildco.example/x", BUILDER), ("https://evilacme.example/x", UNKNOWN),
    ("https://api.stripe.example/x", UNKNOWN), ("={{ $json.url }}", UNKNOWN),
    ("=https://{{ $json.h }}.acme.example/x", UNKNOWN)])
def test_web_addresses(mapped, url, owner):
    report = mapped(edit(scheduled(), "Ping CRM", url=url))
    assert list(owners(report, "host").values()) == [owner]


def test_approved_outside_service(mapped):
    report = mapped(edit(scheduled(), "Ping CRM", url="https://api.stripe.example/x"),
                    third_party_hosts=["api.stripe.example"])
    assert owners(report, "host") == {"api.stripe.example": DECLARED}


def test_alert_goes_to_builder(mapped):
    main = lead_intake()
    main["settings"]["errorWorkflow"] = "alerts0000000001"
    report = mapped([main, alert_flow(text="Ping sam@buildco.example")])
    assert owners(report, "email") == {"sam@buildco.example": BUILDER}


def test_error_workflow_left_behind(mapped):
    main = lead_intake()
    main["settings"]["errorWorkflow"] = "alerts0000000001"
    assert owners(mapped(main), "workflow") == {"alerts0000000001": MISSING}


def test_settings_and_pasted_keys(mapped):
    flow = edit(scheduled(), "Ping CRM", url="=https://crm.acme.example/{{ $env.CRM_PATH }}",
                headerParameters={"parameters": [
                    {"name": "Authorization", "value": "Bearer abcdef0123456789abcdef"}]})
    report = mapped(flow)
    assert owners(report, "env") == {"$env.CRM_PATH": MISSING}
    assert len(owners(report, "secret")) == 1
    assert "abcdef0123456789" not in render(report, "x")


def test_unsupported_node_is_unknown(mapped):
    flow = scheduled()
    flow["nodes"][1]["type"] = "n8n-nodes-base.airtable"
    assert owners(mapped(flow), "node") == {"n8n-nodes-base.airtable": UNKNOWN}


def test_report_never_leaks_logins(mapped, logins):
    text = render(mapped(lead_intake(), logins["builder"]), "Lead intake")
    assert "slack-token" not in text and "PRIVATE KEY" not in text


def test_manifest_typos_are_rejected():
    with pytest.raises(ValueError):
        Manifest.from_dict({"client_domain": ["acme.example"]})


@pytest.mark.parametrize("who,owner", [("client", CLIENT), ("builder", BUILDER),
                                       ("gmail", UNKNOWN), ("revoked", MISSING)])
def test_google_sign_in(mapped, logins, who, owner):
    secrets = {**logins["client"], "goog1": google_sign_in(who)}
    report = mapped(with_google_sign_in(lead_intake()), secrets, client_google_project_numbers=["111"])
    assert owners(report, "login")["Google"] == owner


def test_client_gmail_can_be_listed(mapped, logins):
    secrets = {**logins["client"], "goog1": google_sign_in("gmail")}
    report = mapped(with_google_sign_in(lead_intake()), secrets, client_emails=["someone@gmail.example"])
    assert owners(report, "login")["Google"] == CLIENT


@pytest.mark.parametrize("sheet,owner", [("sheet-acme", CLIENT), ("sheet-shared", BUILDER),
                                         ("sheet-drive", CLIENT), ("sheet-gone", BUILDER)])
def test_who_owns_the_sheet(mapped, logins, sheet, owner):
    secrets = {**logins["client"], "goog1": google_sign_in("client")}
    report = mapped(with_google_sign_in(lead_intake(), sheet), secrets)
    assert owners(report, "sheet") == {sheet: owner}


def test_client_account_on_an_unlisted_google_app(mapped, logins):
    secrets = {**logins["client"], "goog1": google_sign_in("client", "999")}
    report = mapped(with_google_sign_in(lead_intake()), secrets, client_google_project_numbers=["111"])
    assert owners(report, "login")["Google"] == CLIENT
    assert owners(report, "google_app") == {"Google app behind Google": UNKNOWN}


def test_slack_sign_in(mapped, logins):
    flow = lead_intake()
    flow["nodes"][3]["credentials"] = {"slackOAuth2Api": {"id": "slack1", "name": "Slack"}}
    login = {"name": "Slack", "type": "slackOAuth2Api",
             "data": {"oauthTokenData": {"access_token": "builder-slack-token"}}}
    assert owners(mapped(flow, {**logins["client"], "slack1": login}), "login")["Slack"] == BUILDER


# Cases below came from running public workflows that we didn't write.

def test_links_on_a_sticky_note_are_not_dependencies(mapped):
    flow = lead_intake()
    flow["nodes"].append(node("Note", "stickyNote", 1, {
        "content": "Made by https://buildco.example, needs $env.TOKEN"}))
    assert {d.owner for d in mapped(flow).dependencies} == {CLIENT}


def test_key_on_a_sticky_note_is_flagged(mapped):
    flow = lead_intake()
    flow["nodes"].append(node("Note", "stickyNote", 1, {"content": "use sk-" + "a" * 24}))
    assert list(owners(mapped(flow), "secret").values()) == [UNKNOWN]


def test_old_export_with_only_a_login_name(mapped):
    flow = lead_intake()
    flow["nodes"][3]["credentials"] = {"slackApi": "Old Slack"}
    assert owners(mapped(flow), "login")["Old Slack"] == MISSING


def test_step_with_its_login_removed(mapped):
    flow = lead_intake()
    del flow["nodes"][3]["credentials"]
    assert owners(mapped(flow), "login")["none set on Tell sales"] == MISSING


def test_http_step_that_signs_in_without_a_login(mapped):
    flow = edit(lead_intake(), "Save to CRM", authentication="genericCredentialType")
    assert owners(mapped(flow), "login")["none set on Save to CRM"] == MISSING


def test_sheet_never_picked(mapped):
    flow = edit(lead_intake(), "Read owners", documentId={"__rl": True, "mode": "list", "value": ""})
    assert list(owners(mapped(flow), "sheet").values()) == [MISSING]
