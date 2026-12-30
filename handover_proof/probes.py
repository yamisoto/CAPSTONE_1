"""Read-only questions to a service: whose login is this, and what can it open?"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .model import BUILDER, CLIENT, MISSING, UNKNOWN, Manifest

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"


@dataclass
class Endpoints:
    slack: str = "https://slack.com/api"
    google_token: str = "https://oauth2.googleapis.com/token"
    sheets: str = "https://sheets.googleapis.com/v4/spreadsheets"


def _call(url, data=None, headers=None) -> tuple[int, dict]:
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError):
        return 0, {}


class Prober:
    def __init__(self, manifest: Manifest, endpoints: Endpoints | None = None):
        self.manifest = manifest
        self.endpoints = endpoints or Endpoints()

    def login(self, cred_type: str, data: dict) -> tuple[str, str]:
        if cred_type == "slackApi":
            return self._slack_login(data)
        if cred_type == "googleApi":
            return self._google_login(data)
        return UNKNOWN, "This login type can't tell us who owns it"

    def _slack(self, method: str, token: str, **params) -> tuple[int, dict]:
        return _call(f"{self.endpoints.slack}/{method}",
                     urllib.parse.urlencode(params).encode(),
                     {"Authorization": f"Bearer {token}"})

    def _slack_login(self, data: dict) -> tuple[str, str]:
        _, body = self._slack("auth.test", data.get("accessToken", ""))
        if not body:
            return UNKNOWN, "Slack could not be reached"
        if not body.get("ok"):
            return MISSING, f"Slack rejected the login ({body.get('error', 'no reason given')})"
        host = urllib.parse.urlparse(body.get("url", "")).hostname or ""
        team = host.removesuffix(".slack.com")
        if {team, body.get("team_id")} & set(self.manifest.client_slack_teams):
            return CLIENT, f"Slack says it belongs to workspace '{team}'"
        return BUILDER, f"Slack says it belongs to workspace '{team}', not the client's"

    def slack_channel(self, data: dict, channel: str) -> tuple[str, str]:
        _, body = self._slack("conversations.info", data.get("accessToken", ""), channel=channel)
        if body.get("ok"):
            return CLIENT, "The client's Slack login can see it"
        if body.get("error") == "channel_not_found":
            return BUILDER, "The client's Slack login can't find it"
        return UNKNOWN, f"Slack didn't say ({body.get('error', 'no answer')})"

    def _google_login(self, data: dict) -> tuple[str, str]:
        email = data.get("email", "")
        suffix = ".iam.gserviceaccount.com"
        project = email.partition("@")[2].removesuffix(suffix)
        if not email.endswith(suffix):
            return UNKNOWN, "Not a standard Google service account address"
        if not self._google_token(data):
            return MISSING, "Google rejected the login"
        if project in self.manifest.client_google_projects:
            return CLIENT, f"Service account lives in the client's project '{project}'"
        return BUILDER, f"Service account lives in project '{project}', not the client's"

    def _google_token(self, data: dict) -> str:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        def enc(raw: bytes) -> bytes:
            return base64.urlsafe_b64encode(raw).rstrip(b"=")

        now = int(time.time())
        claims = {"iss": data["email"], "scope": SHEETS_SCOPE, "iat": now, "exp": now + 600,
                  "aud": "https://oauth2.googleapis.com/token"}
        body = enc(b'{"alg":"RS256","typ":"JWT"}') + b"." + enc(json.dumps(claims).encode())
        try:
            pem = data["privateKey"].replace("\\n", "\n").encode()
            key = serialization.load_pem_private_key(pem, password=None)
        except (ValueError, KeyError):
            return ""
        jwt = body + b"." + enc(key.sign(body, padding.PKCS1v15(), hashes.SHA256()))
        _, reply = _call(self.endpoints.google_token, urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": jwt.decode()}).encode())
        return reply.get("access_token", "")

    def sheet(self, data: dict, sheet_id: str) -> tuple[str, str]:
        token = self._google_token(data)
        status, _ = _call(f"{self.endpoints.sheets}/{sheet_id}?fields=spreadsheetId",
                          headers={"Authorization": f"Bearer {token}"})
        if status == 200:
            return CLIENT, "The client's Google login can open it (this doesn't prove who owns the file)"
        if status in (403, 404):
            return BUILDER, "The client's Google login can't open it"
        return UNKNOWN, "Google didn't give a clear answer"
