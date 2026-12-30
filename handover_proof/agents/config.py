"""Everything a run can be told, in one place."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class HandoverTarget:
    """The workflow in the repo that the handover check judges."""
    workflow: str
    manifest: str
    extra: list[str] = field(default_factory=list)
    secrets: str = ""    # a path outside the repo. The agents never see it.
    full_run: bool = False


@dataclass
class AgentConfig:
    repo_path: str
    github_repo: str = ""                          # owner/name
    model: str = "anthropic:claude-opus-5-6"       # any provider:model LangChain knows
    effort: str = "medium"                         # Claude only
    max_tokens: int = 64000
    poll_minutes: float = 5
    issue_label: str = "ai-assignable"
    take_unlabelled: bool = False                  # also work on issues nobody labelled
    max_complexity: int = 7                        # issues scored above this are skipped
    map_tokens: int = 4000
    top_k: int = 10
    test_command: str = "python -m pytest -q"
    max_retries: int = 3
    max_model_calls: int = 200                     # across all agents, per task
    sandbox_image: str = "handover-proof-agent:1"
    state_dir: str = "~/.local/state/handover-proof"
    handover: HandoverTarget | None = None

    @classmethod
    def load(cls, path: str | Path) -> "AgentConfig":
        raw = tomllib.loads(Path(path).read_text())
        target = raw.pop("handover", None)
        for name, kind in ((raw, cls), (target or {}, HandoverTarget)):
            unknown = set(name) - set(kind.__dataclass_fields__)
            if unknown:
                raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
        config = cls(**raw, handover=HandoverTarget(**target) if target else None)
        if config.handover and config.handover.secrets:
            secrets = Path(config.handover.secrets).expanduser().resolve()
            if secrets.is_relative_to(Path(config.repo_path).expanduser().resolve()):
                raise ValueError("Keep the client's logins outside the repo")
        return config

    @property
    def repo_key(self) -> str:
        name = self.github_repo or str(Path(self.repo_path).expanduser().resolve())
        return "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")[-60:]

    @property
    def state(self) -> Path:
        folder = Path(self.state_dir).expanduser() / self.repo_key
        folder.mkdir(parents=True, exist_ok=True)
        return folder


def build_model(config: AgentConfig):
    from langchain.chat_models import init_chat_model

    if not config.model.startswith("anthropic:"):
        return init_chat_model(config.model)
    return init_chat_model(
        config.model, max_tokens=config.max_tokens, effort=config.effort, streaming=True,
        # If a safety classifier declines a request, the API retries it on another Claude model.
        betas=["server-side-fallback-2026-07-01"], model_kwargs={"fallbacks": "default"})
