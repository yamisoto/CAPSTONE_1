"""One lead-intake workflow, plus ways a builder can leave themselves in it."""
import copy

P = "n8n-nodes-base."
MANIFEST = {
    "client_domains": ["acme.example"], "client_slack_teams": ["acme"],
    "client_google_projects": ["acme-prod"], "builder_domains": ["buildco.example"],
    "sample_input": {"name": "Dana", "email": "dana@customer.example"},
    "expect_requests": [
        {"host": "crm.acme.example", "method": "POST", "body_contains": "Dana"},
        {"host": "sheets.googleapis.com", "path": "sheet-acme"},
        {"host": "slack.com", "path": "chat.postMessage", "body_contains": "Dana"}],
}


def node(name, kind, version, params, creds=None):
    out = {"id": name, "name": name, "type": P + kind, "typeVersion": version,
           "position": [0, 0], "parameters": params}
    if creds:
        out["credentials"] = creds
    return out


def chain(*names):
    return {a: {"main": [[{"node": b, "type": "main", "index": 0}]]} for a, b in zip(names, names[1:])}


def lead_intake():
    text = "={{ 'New lead: ' + $('Lead form').item.json.body.name }}"
    return {"id": "leadintake000001", "name": "Lead intake", "settings": {"executionOrder": "v1"},
            "nodes": [
                node("Lead form", "webhook", 2, {"httpMethod": "POST", "path": "lead", "options": {}}),
                node("Save to CRM", "httpRequest", 4.2, {
                    "method": "POST", "url": "https://crm.acme.example/leads", "sendBody": True,
                    "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.body) }}", "options": {}}),
                node("Read owners", "googleSheets", 4.5, {
                    "authentication": "serviceAccount",
                    "documentId": {"__rl": True, "mode": "id", "value": "sheet-acme"},
                    "sheetName": {"__rl": True, "mode": "name", "value": "Sheet1"}, "options": {}},
                    {"googleApi": {"id": "goog1", "name": "Google"}}),
                node("Tell sales", "slack", 2.2, {
                    "select": "channel", "channelId": {"__rl": True, "mode": "id", "value": "C0ACME"},
                    "text": text, "otherOptions": {}},
                    {"slackApi": {"id": "slack1", "name": "Slack"}})],
            "connections": chain("Lead form", "Save to CRM", "Read owners", "Tell sales")}


def scheduled():
    return {"id": "nightlysync00001", "name": "Nightly sync", "settings": {"executionOrder": "v1"},
            "nodes": [node("Every night", "scheduleTrigger", 1.2, {
                          "rule": {"interval": [{"triggerAtHour": 2}]}}),
                      node("Ping CRM", "httpRequest", 4.2, {
                          "url": "https://crm.acme.example/sync", "options": {}})],
            "connections": chain("Every night", "Ping CRM")}


def edit(flow, name, **params):
    flow = copy.deepcopy(flow)
    next(n for n in flow["nodes"] if n["name"] == name)["parameters"].update(params)
    return flow


def alert_flow(channel="C0ACME", text="Lead intake failed"):
    return {"id": "alerts0000000001", "name": "Failure alerts", "settings": {"executionOrder": "v1"},
            "nodes": [node("On failure", "errorTrigger", 1, {}),
                      node("Alert", "slack", 2.2, {
                          "select": "channel", "channelId": {"__rl": True, "mode": "id", "value": channel},
                          "text": text, "otherOptions": {}},
                          {"slackApi": {"id": "slack1", "name": "Slack"}})],
            "connections": chain("On failure", "Alert")}


def with_google_sign_in(flow, sheet="sheet-acme"):
    flow = edit(flow, "Read owners", authentication="oAuth2",
                documentId={"__rl": True, "mode": "id", "value": sheet})
    next(n for n in flow["nodes"] if n["name"] == "Read owners")["credentials"] = {
        "googleSheetsOAuth2Api": {"id": "goog1", "name": "Google"}}
    return flow
