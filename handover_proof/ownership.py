"""Lists everything a workflow leans on and works out who owns it."""
from __future__ import annotations

import re

from .model import BUILDER, CLIENT, DECLARED, MISSING, UNKNOWN, Dependency, Manifest, is_under
from .probes import Prober

P = "n8n-nodes-base."
SUPPORTED = {P + n for n in (
    "webhook", "respondToWebhook", "manualTrigger", "scheduleTrigger", "errorTrigger",
    "executeWorkflowTrigger", "executeWorkflow", "httpRequest", "slack", "googleSheets",
    "set", "if", "switch", "merge", "filter", "code", "noOp", "splitInBatches",
    # These only reshape data inside n8n, so there is nothing to own.
    "splitOut", "aggregate", "limit", "sort", "summarize", "removeDuplicates", "renameKeys",
    "dateTime", "markdown", "html", "itemLists",
)}
SERVICE_HOSTS = {P + "slack": ["slack.com"],
                 P + "googleSheets": ["sheets.googleapis.com", "oauth2.googleapis.com",
                                      "www.googleapis.com"]}
URL = re.compile(r"https?://([^/\s\"'`?#]+)")
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
ENV = re.compile(r"\$(env|vars)(?:\.|\[['\"])(\w+)")
SECRET = re.compile(r"xox[abprs]-[\w-]{10,}|sk-[\w-]{20,}|AIza[\w-]{30,}|gh[pousr]_\w{30,}"
                    r"|(?:Bearer|Basic)\s+(?!\{\{)[\w.~+/=-]{16,}")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _locator(value) -> str:
    """n8n stores picked resources either as a plain id or as {__rl, value, mode}."""
    if isinstance(value, dict):
        value = value.get("value", "")
    value = str(value or "")
    match = re.search(r"/spreadsheets/d/([\w-]+)", value)
    return match.group(1) if match else value


class OwnershipMap:
    def __init__(self, workflows: list[dict], secrets: dict[str, dict],
                 manifest: Manifest, prober: Prober):
        self.workflows = workflows
        self.secrets = secrets
        self.manifest = manifest
        self.prober = prober
        self._found: dict[tuple, Dependency] = {}

    def build(self) -> list[Dependency]:
        for workflow in self.workflows:
            label = workflow.get("name", workflow.get("id", "workflow"))
            for node in workflow.get("nodes", []):
                if not node.get("disabled"):
                    self._node(node, f"{label} > {node['name']}")
            error_flow = workflow.get("settings", {}).get("errorWorkflow")
            if error_flow:
                self._workflow_ref(error_flow, f"{label} > error workflow setting")
        return list(self._found.values())

    def _add(self, kind, name, owner, evidence, where, ref=""):
        key = (kind, ref or name)
        if key in self._found:
            if where not in self._found[key].where:
                self._found[key].where.append(where)
        else:
            self._found[key] = Dependency(kind, name, owner, evidence, [where], ref)
        return self._found[key]

    def _workflow_ref(self, ref: str, where: str):
        if ref in {w.get("id") for w in self.workflows}:
            self._add("workflow", ref, CLIENT, "Included in the handover", where)
        elif ref.startswith("="):
            self._add("workflow", ref, UNKNOWN, "Chosen while running, so it can't be checked", where)
        else:
            self._add("workflow", ref, MISSING, "Not included in the handover", where)

    def _node(self, node: dict, where: str):
        params = node.get("parameters", {})
        if node["type"] == P + "stickyNote":
            # A note can't break anything, but a key written on one still leaks.
            self._secret(str(params.get("content", "")), where)
            return
        if node["type"] not in SUPPORTED:
            self._add("node", node["type"], UNKNOWN, "Node type not supported yet", where)

        logins = [self._login(cred_type, cred, where)
                  for cred_type, cred in node.get("credentials", {}).items()]
        if not logins and self._needs_login(node["type"], params):
            self._add("login", f"none set on {node['name']}", MISSING,
                      "The step signs in to something, but no login is attached", where)
        if node["type"] == P + "googleSheets" and params.get("documentId"):
            self._resource("sheet", _locator(params["documentId"]), logins, self.prober.sheet, where)
        if node["type"] == P + "slack" and params.get("channelId"):
            self._resource("slack_channel", _locator(params["channelId"]), logins,
                           self.prober.slack_channel, where)
        if node["type"] == P + "executeWorkflow" and params.get("workflowId"):
            self._workflow_ref(_locator(params["workflowId"]), where)

        if node["type"] == P + "httpRequest" and not URL.search(str(params.get("url", ""))):
            self._add("host", str(params.get("url", "")), UNKNOWN,
                      "The address is built while running, so it can't be checked", where)
        for text in _strings(params):
            self._text(text, where)

    @staticmethod
    def _needs_login(kind: str, params: dict) -> bool:
        if kind == P + "httpRequest":
            return params.get("authentication", "none") != "none"
        return kind in SERVICE_HOSTS

    def _login(self, cred_type: str, cred: dict | str, where: str) -> Dependency:
        if isinstance(cred, str):  # exports from old n8n versions hold only the name
            cred = {"name": cred}
        name = cred.get("name") or cred_type
        ref = cred.get("id") or name
        if ("login", ref) in self._found:
            return self._add("login", name, "", "", where, ref)
        if ref not in self.secrets:
            owner, evidence = MISSING, "No client login was supplied for it"
        else:
            owner, evidence = self.prober.login(cred_type, self.secrets[ref]["data"])
            if owner == UNKNOWN and name in self.manifest.declared_credentials:
                owner, evidence = DECLARED, "The client says it is theirs. Not verified"
            app = self.prober.google_app(cred_type, self.secrets[ref]["data"])
            if app:
                app_owner, why = app
                if app_owner == UNKNOWN and name in self.manifest.declared_credentials:
                    app_owner, why = DECLARED, "The client says it is theirs. Not verified"
                self._add("google_app", f"Google app behind {name}", app_owner, why, where)
        return self._add("login", name, owner, evidence, where, ref)

    def _resource(self, kind, ref, logins, probe, where):
        if not ref:
            self._add(kind, f"none picked in {where}", MISSING, "Nothing is selected in this step", where)
            return
        if ref.startswith("="):
            self._add(kind, ref, UNKNOWN, "Chosen while running, so it can't be checked", where)
            return
        usable = next((d for d in logins if d.owner == CLIENT), None)
        if not usable:
            self._add(kind, ref, UNKNOWN, "Can't be checked without a client login", where)
            return
        self._add(kind, ref, *probe(self.secrets[usable.ref]["data"], ref), where)

    def _text(self, text: str, where: str):
        m = self.manifest
        for raw in URL.findall(text):
            host = raw.rpartition("@")[2].partition(":")[0].lower()
            if "{" in host:
                owner, why = UNKNOWN, "The address is built while running, so it can't be checked"
            elif is_under(host, m.builder_domains):
                owner, why = BUILDER, "On the builder's domain"
            elif is_under(host, m.client_domains):
                owner, why = CLIENT, "On the client's domain"
            elif is_under(host, m.third_party_hosts):
                owner, why = DECLARED, "Listed as an approved outside service"
            else:
                owner, why = UNKNOWN, "Not on the client's domain or the approved list"
            self._add("host", host, owner, why, where)
        for match in EMAIL.finditer(text):
            address = match.group(0).lower()
            owner = m.owner_of(address)
            if owner == BUILDER:
                self._add("email", address, BUILDER, "The builder's address", where)
            elif owner == UNKNOWN:
                self._add("email", address, UNKNOWN,
                          "On neither the client's nor the builder's list", where)
        for source, key in ENV.findall(text):
            if key in m.env:
                self._add("env", f"${source}.{key}", DECLARED, "Listed in the handover", where)
            else:
                self._add("env", f"${source}.{key}", MISSING,
                          "Set on the builder's n8n and not handed over", where)
        self._secret(text, where)

    def _secret(self, text: str, where: str):
        if SECRET.search(text):
            self._add("secret", f"key pasted into {where}", UNKNOWN,
                      "A key is written into the workflow, so its owner can't be checked", where)
