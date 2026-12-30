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

GOOGLE_SCOPES = ("https://www.googleapis.com/auth/spreadsheets.readonly "
                 "https://www.googleapis.com/auth/drive.metadata.readonly")
GOOGLE_OAUTH = {"googleSheetsOAuth2Api", "googleOAuth2Api"}


@dataclass
class Endpoints:
    slack: str = "https://slack.com/api"
    google_token: str = "https://oauth2.googleapis.com/token"
    sheets: str = "https://sheets.googleapis.com/v4/spreadsheets"
    drive: str = "https://www.googleapis.com/drive/v3"


def _call(url, data=None, headers=None) -> tuple[int, dict]:
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError):
        return 0, {}


def _oauth(data: dict) -> dict:
    tokens = data.get("oauthTokenData") or {}
    return json.loads(tokens) if isinstance(tokens, str) else tokens


def _slack_token(data: dict) -> str:
    tokens = _oauth(data)
    return (data.get("accessToken") or tokens.get("access_token")
            or tokens.get("authed_user", {}).get("access_token", ""))


class Prober:
    def __init__(self, manifest: Manifest, endpoints: Endpoints | None = None):
        self.manifest = manifest
        self.endpoints = endpoints or Endpoints()

    def login(self, cred_type: str, data: dict) -> tuple[str, str]:
        if cred_type in ("slackApi", "slackOAuth2Api"):
            return self._slack_login(data)
        if cred_type == "googleApi":
            return self._google_login(data)
        if cred_type in GOOGLE_OAUTH:
            return self._google_oauth_login(data)
        return UNKNOWN, "This login type can't tell us who owns it"

    def _slack(self, method: str, token: str, **params) -> tuple[int, dict]:
        return _call(f"{self.endpoints.slack}/{method}",
                     urllib.parse.urlencode(params).encode(),
                     {"Authorization": f"Bearer {token}"})

    def _slack_login(self, data: dict) -> tuple[str, str]:
        _, body = self._slack("auth.test", _slack_token(data))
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
        _, body = self._slack("conversations.info", _slack_token(data), channel=channel)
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

    def _google_oauth_login(self, data: dict) -> tuple[str, str]:
        token = self._google_token(data)
        if not token:
            return MISSING, "Google rejected the login. It may have expired or been revoked"
        _, body = _call(f"{self.endpoints.drive}/about?fields=user(emailAddress)",
                        headers={"Authorization": f"Bearer {token}"})
        email = body.get("user", {}).get("emailAddress", "")
        if not email:
            return UNKNOWN, "Google didn't say which account it is signed in to"
        return self._describe(email, "Signed in as")

    def _describe(self, email: str, lead: str) -> tuple[str, str]:
        owner = self.manifest.owner_of(email)
        tail = {CLIENT: "", BUILDER: ", the builder's account",
                UNKNOWN: ", which is on neither the client's nor the builder's list"}[owner]
        return owner, f"{lead} {email}{tail}"

    def google_app(self, cred_type: str, data: dict) -> tuple[str, str] | None:
        """A Google sign-in stops working if whoever owns the app behind it deletes that app."""
        if cred_type not in GOOGLE_OAUTH:
            return None
        number = data.get("clientId", "").partition("-")[0]
        if not number:
            return UNKNOWN, "The login doesn't name its Google app"
        if number in self.manifest.client_google_project_numbers:
            return CLIENT, f"Registered in the client's Google project {number}"
        return UNKNOWN, (f"Registered in Google project {number}, which isn't on the client's list. "
                         "If the builder owns it, this login dies when they delete it")

    def _google_token(self, data: dict) -> str:
        if "oauthTokenData" not in data:
            return self._service_account_token(data)
        _, reply = _call(self.endpoints.google_token, urllib.parse.urlencode({
            "grant_type": "refresh_token", "client_id": data.get("clientId", ""),
            "client_secret": data.get("clientSecret", ""),
            "refresh_token": _oauth(data).get("refresh_token", "")}).encode())
        return reply.get("access_token", "")

    def _service_account_token(self, data: dict) -> str:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        def enc(raw: bytes) -> bytes:
            return base64.urlsafe_b64encode(raw).rstrip(b"=")

        now = int(time.time())
        claims = {"iss": data["email"], "scope": GOOGLE_SCOPES, "iat": now, "exp": now + 600,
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
        _, file = _call(f"{self.endpoints.drive}/files/{sheet_id}"
                        "?fields=owners(emailAddress)&supportsAllDrives=true",
                        headers={"Authorization": f"Bearer {token}"})
        if file.get("owners"):
            return self._describe(file["owners"][0]["emailAddress"], "Owned by")
        # No owner: a shared drive, or the Drive API is off. Fall back to "can it be opened?"
        status, _ = _call(f"{self.endpoints.sheets}/{sheet_id}?fields=spreadsheetId",
                          headers={"Authorization": f"Bearer {token}"})
        if status == 200:
            return CLIENT, "The client's Google login can open it (this doesn't prove who owns the file)"
        if status in (403, 404):
            return BUILDER, "The client's Google login can't open it"
        return UNKNOWN, "Google didn't give a clear answer"
