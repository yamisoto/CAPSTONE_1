"""A stand-in for Slack and Google that knows who owns what."""
import base64
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from handover_proof.probes import Endpoints

SLACK = {"client-slack-token": ("acme", "TACME"), "builder-slack-token": ("buildco", "TBUILD")}
CHANNELS = {"client-slack-token": {"C0ACME"}, "builder-slack-token": {"C0BUILD"}}
SHEETS = {"acme-prod": {"sheet-acme"}, "buildco-dev": {"sheet-builder", "sheet-acme"}}
OWNERS = {"sheet-acme": "ops@acme.example", "sheet-builder": "sam@buildco.example",
          "sheet-shared": "sam@buildco.example"}
SIGNED_IN = {"client-refresh": "ops@acme.example", "builder-refresh": "sam@buildco.example",
             "gmail-refresh": "someone@gmail.example"}
OPENS = {"client-refresh": {"sheet-acme", "sheet-shared", "sheet-drive"}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _send(self, status, body):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        form = dict(urllib.parse.parse_qsl(raw))
        token = self.headers.get("authorization", "").removeprefix("Bearer ")
        if self.path == "/token" and form["grant_type"] == "refresh_token":
            known = form["refresh_token"] in SIGNED_IN
            return self._send(200 if known else 400, {"access_token": form["refresh_token"]} if known else {})
        if self.path == "/token":
            part = form["assertion"].split(".")[1]
            issuer = json.loads(base64.urlsafe_b64decode(part + "=="))["iss"]
            project = issuer.split("@")[1].split(".")[0]
            return self._send(200, {"access_token": project}) if project in SHEETS else self._send(400, {})
        if token not in SLACK:
            return self._send(200, {"ok": False, "error": "invalid_auth"})
        if self.path == "/slack/auth.test":
            team, team_id = SLACK[token]
            return self._send(200, {"ok": True, "url": f"https://{team}.slack.com/", "team_id": team_id})
        found = form.get("channel") in CHANNELS[token]
        self._send(200, {"ok": True} if found else {"ok": False, "error": "channel_not_found"})

    def do_GET(self):
        token = self.headers.get("authorization", "").removeprefix("Bearer ")
        if self.path.startswith("/drive/about"):
            return self._send(200, {"user": {"emailAddress": SIGNED_IN[token]}})
        if self.path.startswith("/drive/files/"):
            sheet = self.path.split("/")[3].split("?")[0]
            if sheet not in OPENS.get(token, ()):
                return self._send(404, {})
            return self._send(200, {"owners": [{"emailAddress": OWNERS[sheet]}]} if sheet in OWNERS else {})
        sheet = self.path.split("/")[2].split("?")[0]
        self._send(200 if sheet in SHEETS.get(token, OPENS.get(token, ())) else 403, {})


@pytest.fixture(scope="session")
def endpoints():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    yield Endpoints(f"{base}/slack", f"{base}/token", f"{base}/sheets", f"{base}/drive")
    server.shutdown()


@pytest.fixture(scope="session")
def logins():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()

    def slack(who):
        return {"name": "Slack", "type": "slackApi", "data": {"accessToken": f"{who}-slack-token"}}

    def google(project):
        return {"name": "Google", "type": "googleApi", "data": {
            "email": f"bot@{project}.iam.gserviceaccount.com", "privateKey": key}}

    return {"client": {"slack1": slack("client"), "goog1": google("acme-prod")},
            "builder": {"slack1": slack("builder"), "goog1": google("buildco-dev")}}


def google_sign_in(who, project_number="111"):
    return {"name": "Google", "type": "googleSheetsOAuth2Api", "data": {
        "clientId": f"{project_number}-abc.apps.googleusercontent.com", "clientSecret": "s",
        "oauthTokenData": {"access_token": "old", "refresh_token": f"{who}-refresh",
                           "token_type": "Bearer", "expires_in": 3599}}}
