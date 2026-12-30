"""Watches for issues and takes each one from start to pull request."""
from __future__ import annotations

import json
import queue
import threading
from collections.abc import Callable
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .config import AgentConfig, build_model
from .github import GitHub
from .memory import DONE, FAILED, PR_OPENED, SKIPPED, Episodes, Issue, Lessons, TaskMemory
from .repomap import CodeIndex, RepoMap
from .team import TaskStopped, Team
from .workspace import Workspace, git, repo_files


class Session:
    """approve(request) returns {"decision": "approve" or "reject", "note": ""}. It may block."""

    def __init__(self, config: AgentConfig, approve: Callable[[dict], dict],
                 emit: Callable[[str, str, str], None] = lambda kind, agent, text: None,
                 model=None, github: GitHub | None = None, embed=None, endpoints=None):
        import chromadb
        from chromadb.config import Settings

        self.config, self.approve, self.emit, self.endpoints = config, approve, emit, endpoints
        self.repo = Path(config.repo_path).expanduser().resolve()
        self.github = github or GitHub(config.github_repo)
        self.model = model or build_model(config)
        chroma = chromadb.PersistentClient(str(config.state / "chroma"), Settings(anonymized_telemetry=False))
        self.lessons = Lessons(chroma, config.repo_key, embed)
        self._make_index = lambda: CodeIndex(self.repo, chroma, config.repo_key, embed)
        self.episodes = Episodes(config.state / "sessions.sqlite", config.repo_key)
        self.active: TaskMemory | None = None
        self.seen: set[int] = self.episodes.recently_failed()   # not retried this session
        self._stop, self._wake = threading.Event(), threading.Event()
        self._typed: queue.Queue[Issue] = queue.Queue()
        self._cancel = ""

    # Finding work

    def poll(self) -> list[Issue]:
        self.learn_from_merged()
        label = "" if self.config.take_unlabelled else self.config.issue_label
        waiting = {p["issue"] for p in self.episodes.waiting_prs()}
        active = self.active.issue.number if self.active else None
        found = [i for i in self.github.open_issues(label)
                 if i.number not in self.seen and i.number not in waiting and i.number != active]
        for issue in found:
            self.emit("issue", str(issue.number), issue.title)
        self.emit("poll", "orchestrator", f"{len(found)} issues to work on")
        return found

    def learn_from_merged(self):
        for entry in self.episodes.waiting_prs():
            pull = self.github.pull(entry["pr"])
            if pull.get("merged"):
                self.lessons.learn(entry)
                self.emit("lesson", "orchestrator", f"Learned from pull request {entry['pr']}")
            if pull.get("merged") or pull.get("state") == "closed":
                self.episodes.settled(entry["pr"])

    def watch(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self._run_typed()
                for issue in self.poll():
                    if self._stop.is_set():
                        break
                    self.run(issue)
                    self._run_typed()
            except Exception as exc:   # GitHub being down shouldn't end the watch
                self.emit("error", "orchestrator", f"{type(exc).__name__}: {exc}")
            if self._typed.empty():
                self._wake.wait(self.config.poll_minutes * 60)

    def submit(self, text: str):
        """Adds a task someone typed. It runs next."""
        self._typed.put(Issue(None, text.strip().splitlines()[0][:120], text))
        self._wake.set()

    def _run_typed(self):
        while not self._typed.empty() and not self._stop.is_set():
            self.run(self._typed.get())

    def skip(self):
        """Drops the current task at the next step."""
        if self.active:
            self._cancel = "Skipped by a person"

    def stop(self):
        self._cancel = "Stopped before it finished"
        self._stop.set()
        self._wake.set()

    def close(self):
        self.stop()
        self.episodes.close()

    # Doing it

    def run(self, issue: Issue) -> TaskMemory:
        self._cancel, task = "", TaskMemory(issue)
        self.active = task
        self.emit("task", str(issue.number or ""), issue.title)
        if issue.number is not None:
            self.seen.add(issue.number)
        space = None
        try:
            if git(self.repo, "status", "--porcelain", "--untracked-files=no").strip():
                raise TaskStopped("The repo has uncommitted changes. Commit or stash them first")
            base = git(self.repo, "rev-parse", "HEAD").strip()
            repo_map = RepoMap(self.repo, self.config.state / "map.json", self.config.map_tokens).build()
            task.repo_map = repo_map.render()
            space = Workspace(repo_files(self.repo), self.config.sandbox_image)
            space.upload_files([("/working/repo_map.md", task.repo_map.encode())])
            team = Team(self.config, self.model, task, space, repo_map, self._index(repo_map), self.github,
                        base, self.emit, self._history(),
                        lambda t: self.lessons.similar(f"{t.issue.title}\n{t.issue.body}"[:2000], t.task_type),
                        self.endpoints, lambda: self._cancel)
            self._drive(team.build(InMemorySaver()), task)
            if task.state != PR_OPENED:
                raise TaskStopped(f"The agents finished without opening a pull request ({task.state})")
            if self.github.pull(task.pr_number).get("mergeable") is False:
                raise TaskStopped(f"{task.pr_url} has a merge conflict. A person needs to resolve it")
            task.move(DONE)
        except TaskStopped as stop:
            task.move(stop.state)
            task.reason = str(stop)
        except Exception as exc:
            task.move(FAILED)
            task.reason = f"{type(exc).__name__}: {exc}"[:1000]
        finally:
            if space:
                space.close()
            self.emit("state", "orchestrator", f"{task.state} {task.reason or task.pr_url}".strip())
            # Quitting isn't a failure, so a task cut short that way is picked up again next time.
            if not (self._stop.is_set() and task.state == SKIPPED):
                self.episodes.record(task)
            task.clear()
            self.active = None
        return task

    def _index(self, repo_map: RepoMap):
        ready: list[CodeIndex] = []

        def get() -> CodeIndex:   # built only if an agent asks for it
            if not ready:
                index = self._make_index()
                index.sync(repo_map.files)
                ready.append(index)
            return ready[0]
        return get

    def _history(self) -> str:
        rows = []
        for session in self.episodes.recent(3):
            for t in session["tasks"][-10:]:
                name = f"#{t['issue']}" if t["issue"] is not None else "typed task"
                rows.append(f"- {name} {t['title']}: {t['outcome']}. {t['reason'][:200]}".strip())
        return "\n".join(rows)

    def _drive(self, agent, task: TaskMemory):
        config = {"configurable": {"thread_id": "task"}, "recursion_limit": 1000}
        todo: object = {"messages": [{"role": "user", "content": self._opening(task.issue)}]}
        while todo is not None:
            waiting = {}
            for _, update in agent.stream(todo, config, stream_mode="updates", subgraphs=True):
                for node, value in update.items():
                    if node == "__interrupt__":
                        waiting.update({i.id: i.value for i in value})
                    elif isinstance(value, dict):
                        self._show(value)
            todo = None
            if waiting:
                answers = {}
                for key, request in waiting.items():
                    self.emit("approval", "orchestrator", request["title"])
                    answers[key] = self.approve(request)
                    if self._cancel:
                        raise TaskStopped(self._cancel, SKIPPED)
                    self.emit("approval", "person", answers[key].get("decision", "reject"))
                todo = Command(resume=answers)

    @staticmethod
    def _opening(issue: Issue) -> str:
        name = f"Issue #{issue.number}" if issue.number is not None else "Task"
        return f"{name}: {issue.title}\n\n{issue.body[:8000]}"

    def _show(self, update: dict):
        messages = update.get("messages") or []
        messages = getattr(messages, "value", messages)
        for message in messages if isinstance(messages, list) else [messages]:
            if getattr(message, "type", "") != "ai":
                continue
            who = message.name or "agent"
            if message.text.strip():
                self.emit("said", who, message.text.strip())
            for call in message.tool_calls:
                self.emit("tool", who, f"{call['name']} {json.dumps(call['args'], ensure_ascii=False)[:300]}")
        if update.get("todos"):
            self.emit("todos", "", json.dumps(update["todos"]))
