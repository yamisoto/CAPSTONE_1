"""Three kinds of memory: this task, past sessions, and lessons from merged work."""
from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

TRIAGED, EXPLORING, IMPLEMENTING, TESTING, PR_OPENED, DONE, FAILED, SKIPPED = (
    "TRIAGED", "EXPLORING", "IMPLEMENTING", "TESTING", "PR_OPENED", "DONE", "FAILED", "SKIPPED")
MOVES = {
    "NEW": {TRIAGED, SKIPPED, FAILED}, TRIAGED: {EXPLORING, SKIPPED, FAILED},
    EXPLORING: {IMPLEMENTING, SKIPPED, FAILED}, IMPLEMENTING: {TESTING, SKIPPED, FAILED},
    TESTING: {IMPLEMENTING, PR_OPENED, SKIPPED, FAILED}, PR_OPENED: {DONE, FAILED},
    DONE: set(), FAILED: set(), SKIPPED: set(),
}


@dataclass
class Issue:
    number: int | None      # None for a task someone typed in
    title: str
    body: str = ""
    author: str = ""
    url: str = ""
    labels: list[str] = field(default_factory=list)


@dataclass
class TaskMemory:
    """Working memory. Lives only as long as the task."""
    issue: Issue
    state: str = "NEW"
    task_type: str = ""
    complexity: int = 0
    skill: str = ""
    repo_map: str = ""
    files: list[str] = field(default_factory=list)
    lessons: list[str] = field(default_factory=list)
    diff: str = ""
    tests: str = ""
    tested: str = ""         # fingerprint of the files that last passed
    failures: int = 0
    branch: str = ""
    commit: str = ""
    changed: list[str] = field(default_factory=list)
    approach: str = ""
    pr_url: str = ""
    pr_number: int = 0
    reason: str = ""
    started: float = field(default_factory=time.time)

    def move(self, state: str):
        if state == self.state:
            return
        if state not in MOVES[self.state]:
            raise ValueError(f"A task can't go from {self.state} to {state}")
        self.state = state

    def brief(self, skill_text: str) -> str:
        """What a subagent is told when it starts. Paths only, never file contents."""
        parts = [f"Task: {self.issue.title}", self.issue.body[:4000], f"Type: {self.task_type}", skill_text,
                 "The repo is in /sandbox. The repo map is in /working/repo_map.md."]
        if self.files:
            parts.append("Likely files:\n" + "\n".join(self.files))
        if self.lessons:
            parts.append("Lessons from earlier merged work. They may not apply:\n" + "\n".join(self.lessons))
        if self.tests:
            parts.append(f"Last test result (failed runs so far: {self.failures}):\n{self.tests}")
        if self.diff:
            parts.append("The current diff is in /working/proposed_diff.txt.")
        return "\n\n".join(p for p in parts if p)

    def clear(self):
        fresh = TaskMemory(self.issue)
        for name in ("repo_map", "files", "lessons", "diff", "tests", "tested", "failures"):
            setattr(self, name, getattr(fresh, name))


class Episodes:
    """What happened in each session, kept in a LangGraph store on disk."""

    def __init__(self, path: Path, repo_key: str):
        from langgraph.store.sqlite import SqliteStore
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.store = SqliteStore(self._db)
        self.store.setup()
        self.repo, self.session = repo_key, uuid.uuid4().hex[:12]
        self.started = time.time()
        self.tasks: list[dict] = []

    def record(self, task: TaskMemory):
        entry = {"issue": task.issue.number, "title": task.issue.title, "type": task.task_type,
                 "files": task.changed, "outcome": task.state, "reason": task.reason,
                 "approach": task.approach, "pr": task.pr_number,
                 "seconds": round(time.time() - task.started)}
        self.tasks.append(entry)
        # Saved after every task, so a crash doesn't lose the session.
        self.store.put((self.repo, "sessions"), self.session, {"started": self.started, "tasks": self.tasks})
        if task.pr_number:
            self.store.put((self.repo, "open_prs"), str(task.pr_number), entry)

    def recent(self, count: int = 3) -> list[dict]:
        found = self.store.search((self.repo, "sessions"), limit=1000)
        past = [i.value for i in found if i.key != self.session]
        return sorted(past, key=lambda s: s["started"], reverse=True)[:count]

    def recently_failed(self) -> set[int]:
        latest: dict[int, str] = {}
        for session in reversed(self.recent()):
            for task in session["tasks"]:
                if task["issue"] is not None:
                    latest[task["issue"]] = task["outcome"]
        return {n for n, outcome in latest.items() if outcome in (FAILED, SKIPPED)}

    def waiting_prs(self) -> list[dict]:
        return [i.value for i in self.store.search((self.repo, "open_prs"), limit=1000)]

    def settled(self, pr: int):
        self.store.delete((self.repo, "open_prs"), str(pr))

    def close(self):
        self._db.close()


class Lessons:
    """What worked before, found by meaning. Only merged pull requests teach anything."""

    def __init__(self, client, repo_key: str, embed=None):
        self.repo = repo_key
        options = {"embedding_function": embed} if embed else {}
        self.store = client.get_or_create_collection("lessons", configuration={"hnsw": {"space": "cosine"}}, **options)

    def learn(self, entry: dict):
        text = (f"{entry['title']}. Files: {', '.join(entry['files'][:10])}. "
                f"What worked: {entry['approach']}")
        self.store.upsert(ids=[f"{self.repo}:{entry['pr']}"], documents=[text[:2000]],
                          metadatas=[{"repo": self.repo, "type": entry["type"], "pr": entry["pr"]}])

    def similar(self, query: str, task_type: str = "", k: int = 3) -> list[str]:
        def find(where, n):
            return self.store.query(query_texts=[query], n_results=n, where=where)["documents"][0]
        if not self.store.count():
            return []
        same = find({"$and": [{"repo": self.repo}, {"type": task_type}]}, k) if task_type else []
        return list(dict.fromkeys([*same, *find({"repo": self.repo}, k)]))[:k]


