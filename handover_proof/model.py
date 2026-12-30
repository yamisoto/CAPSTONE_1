"""Shared types."""
from __future__ import annotations

from dataclasses import dataclass, field

CLIENT = "client"      # shown to belong to the client
BUILDER = "builder"    # belongs to the builder, or out of the client's reach
MISSING = "missing"    # the workflow needs it and it was not handed over
UNKNOWN = "unknown"    # ownership could not be established
DECLARED = "declared"  # the client says it is theirs; nothing verified it


@dataclass
class Manifest:
    """What the client owns, and what a correct run looks like."""
    client_domains: list[str] = field(default_factory=list)
    client_slack_teams: list[str] = field(default_factory=list)
    client_emails: list[str] = field(default_factory=list)
    client_google_projects: list[str] = field(default_factory=list)
    client_google_project_numbers: list[str] = field(default_factory=list)
    builder_domains: list[str] = field(default_factory=list)
    builder_emails: list[str] = field(default_factory=list)
    third_party_hosts: list[str] = field(default_factory=list)
    declared_credentials: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    sample_input: dict | None = None
    expect_requests: list[dict] = field(default_factory=list)
    expect_response: dict = field(default_factory=dict)  # status, body_contains
    mock_responses: list[dict] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict) -> "Manifest":
        unknown = set(raw) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Unknown manifest keys: {', '.join(sorted(unknown))}")
        return cls(**raw)

    def owner_of(self, email: str) -> str:
        email = email.lower()
        domain = email.partition("@")[2]
        if email in self.client_emails or is_under(domain, self.client_domains):
            return CLIENT
        if email in self.builder_emails or is_under(domain, self.builder_domains):
            return BUILDER
        return UNKNOWN


def is_under(host: str, domains: list[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


@dataclass
class Dependency:
    kind: str       # login, google_app, host, sheet, slack_channel, workflow, env, email, secret, node
    name: str
    owner: str
    evidence: str
    where: list[str]
    ref: str = ""   # credential id, sheet id and so on


@dataclass
class RunResult:
    status: str                       # success, error, not_run
    failed_node: str = ""
    error: str = ""
    requests: list[dict] = field(default_factory=list)
    response: dict | None = None      # what the webhook caller got back
    unmet: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "success" and not self.unmet
