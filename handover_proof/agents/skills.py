"""Reusable ways of working. The task type decides which one is loaded."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Skill:
    name: str
    instructions: str
    workflow_steps: tuple[str, ...]
    example_prompts: tuple[str, ...]
    forbidden_actions: tuple[str, ...]
    checklist: tuple[str, ...] = ()

    def render(self) -> str:
        def rows(title, items):
            return f"{title}:\n" + "\n".join(f"- {x}" for x in items) if items else ""
        return "\n".join(filter(None, [
            f"Skill: {self.name}", self.instructions, "Steps: " + " -> ".join(self.workflow_steps),
            rows("Check", self.checklist), rows("Never", self.forbidden_actions)]))


_ALL = [
    Skill("bug_fix_skill",
          "Reproduce the bug with a failing test before you change any code. Then make that test pass "
          "with the smallest change that fixes the cause.",
          ("reproduce", "localize", "fix", "verify"),
          ("Login crashes when the email is empty", "Total is wrong for refunds"),
          ("Change or delete a test to make it pass", "Catch an error only to hide it"),
          ("Start from the last line of the stack trace that is in this repo",
           "Python: None or empty input, off by one, shared default arguments, wrong exception caught",
           "JavaScript: missing await, undefined fields, == instead of ===, lost `this`",
           "Look for the same mistake elsewhere")),
    Skill("feature_addition_skill",
          "Read a similar feature that already exists and follow its pattern. Keep existing callers "
          "working. Document what you add.",
          ("explore_pattern", "design", "implement", "test", "document"),
          ("Add a --json option to the report command", "Support Airtable logins"),
          ("Rename or remove something public without being asked", "Add a dependency without saying so"),
          ("Names match the ones around them", "New options have safe defaults",
           "Bad input gives a clear error", "Old calls still work")),
    Skill("dependency_update_skill",
          "Work out what changed between the two versions, update the version and the lockfile together, "
          "and run every test. There is no network here, so say so if you need release notes you don't have.",
          ("check_changelog", "update", "resolve_conflicts", "test_all"),
          ("Move from pydantic 1 to 2", "Bump lodash to fix a security alert"),
          ("Install packages from the network", "Edit a lockfile hash by hand",
           "Loosen a version range just to avoid a conflict"),
          ("pip: dropped Python versions, renamed imports, changed defaults",
           "npm: ESM-only releases, peer dependency ranges, Node version",
           "cargo: feature flags, minimum Rust version, trait changes")),
    Skill("documentation_skill",
          "Match the style of the docs that are there. Check every claim against the code and include a "
          "short example. Update the README if public behaviour changed.",
          ("read_existing", "draft", "review_accuracy", "update_index"),
          ("Explain the manifest file", "The install steps are out of date"),
          ("Describe behaviour you have not seen in the code", "Change code to fit the docs"),
          ("Commands run as written", "Links and file names exist")),
    Skill("handover_repair_skill",
          "Make an n8n workflow run without the person who built it. Replace whatever the builder owns "
          "with what the client owns, using only values given in the issue or the repo.",
          ("read_findings", "replace_builder_owned", "keep_behaviour", "recheck"),
          ("Slack alerts still go to the builder's channel", "The webhook relay is on the builder's server"),
          ("Change the handover manifest", "Invent an id, address or login",
           "Delete or disable a step to make the check pass", "Write a key into a workflow"),
          ("Logins refer to the client's credential id", "Sheets, channels and servers are the client's",
           "Alerts go to the client", "Every step still does the same job",
           "If the client's value isn't known, stop and say exactly what is needed")),
]
SKILLS = {s.name: s for s in _ALL}
BY_TYPE = {"bug_fix": "bug_fix_skill", "feature_addition": "feature_addition_skill",
           "dependency_update": "dependency_update_skill", "documentation": "documentation_skill",
           "config_change": "handover_repair_skill"}


def load(task_type: str) -> Skill:
    return SKILLS[BY_TYPE[task_type]]
