"""The four-panel terminal screen."""
from __future__ import annotations

import json
import queue
import threading

from rich.markup import escape
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, RichLog, Static

from .config import AgentConfig
from .memory import DONE, FAILED, SKIPPED
from .session import Session

MARKS = {"open": "[cyan]●[/] open", "working": "[yellow]◐[/] in progress", DONE: "[green]✓[/] done",
         FAILED: "[red]✗[/] failed", SKIPPED: "[dim]→ skipped[/]"}
BOXES = {"completed": "[green]\\[✓][/]", "in_progress": "[yellow]\\[~][/]"}
COLOURS = {"blocked": "red", "error": "red", "approval": "yellow", "tests": "cyan", "tool": "dim", "state": "green"}


class NewTask(ModalScreen[str]):
    BINDINGS = [Binding("escape", "dismiss('')", "Cancel")]
    CSS = "NewTask { align: center middle; } Input { width: 80%; }"

    def compose(self) -> ComposeResult:
        yield Input(placeholder="Describe the task, then press Enter. Esc to cancel")

    def on_input_submitted(self, event: Input.Submitted):
        self.dismiss(event.value.strip())


class Inspect(ModalScreen[None]):
    BINDINGS = [Binding("a", "answer('approve')", "Approve"), Binding("r", "answer('reject')", "Reject"),
                Binding("escape,x,q", "dismiss", "Close")]
    CSS = "Inspect { align: center middle; } VerticalScroll { width: 90%; height: 90%; border: round yellow; }"

    def __init__(self, text: str):
        super().__init__()
        self.text = text

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(self.text, markup=False)

    def action_answer(self, decision: str):
        self.dismiss()
        self.app.action_answer(decision)


class CodePilot(App):
    TITLE = "Handover Proof"
    CSS = """
    Grid { grid-size: 2 2; grid-columns: 2fr 3fr; }
    .panel { border: round $primary; padding: 0 1; }
    #approval.waiting { border: heavy $warning; }
    Grid.logs { grid-size: 1 1; } Grid.logs .panel { display: none; } Grid.logs #logs { display: block; }
    """
    BINDINGS = [
        Binding("i", "new_task", "New task"), Binding("s", "skip", "Skip issue"),
        Binding("a", "answer('approve')", "Approve"), Binding("r", "answer('reject')", "Reject"),
        Binding("x", "inspect", "Inspect"), Binding("l", "logs", "Logs"), Binding("q", "leave", "Quit"),
    ]

    def __init__(self, config: AgentConfig, **parts):
        super().__init__()
        # The agents work in another thread. Events and answers cross over in queues.
        self.events: queue.Queue = queue.Queue()
        self.answers: queue.Queue = queue.Queue()
        self.request: dict | None = None
        self.issues: dict[str, list[str]] = {}
        self.now = {"id": "", "title": "", "state": "", "agent": "", "todos": []}
        self.session = Session(config, self._approve, lambda *event: self.events.put(event), **parts)
        self.worker = threading.Thread(target=self.session.watch, daemon=True)

    def compose(self) -> ComposeResult:
        with Grid():
            for name, title in (("issues", "GitHub Issues"), ("task", "Active Task")):
                box = VerticalScroll(Static(id=f"{name}-text"), id=name, classes="panel")
                box.border_title = title
                yield box
            logs = RichLog(id="logs", classes="panel", wrap=True, markup=True, max_lines=5000, min_width=20)
            logs.border_title = "Agent Logs"
            yield logs
            box = VerticalScroll(Static("Nothing needs you right now", id="approval-text"), id="approval",
                                 classes="panel")
            box.border_title = "Human Approval"
            yield box
        yield Footer()

    def on_mount(self):
        self._draw()
        self.set_interval(0.1, self._read_events)
        self.worker.start()

    # From the agents' thread

    def _approve(self, request: dict) -> dict:
        self.events.put(("ask", "", request))
        return self.answers.get()

    # On the screen's thread

    def _read_events(self):
        changed = False
        while not self.events.empty():
            self._take(*self.events.get())
            changed = True
        if changed:
            self._draw()

    def _take(self, kind: str, agent: str, text):
        if kind == "ask":
            self.request = text
            return
        if kind == "todos":
            self.now["todos"] = json.loads(text)
            return
        if kind == "issue":
            self.issues[agent] = [text, "open"]
            return
        if kind == "task":
            self.now = {"id": agent, "title": text, "state": "NEW", "agent": "orchestrator", "todos": []}
            self.issues[agent or f"typed: {text}"] = [text, "working"]
            text = f"Started {text}"
        elif kind == "state":
            state = self.now["state"] = text.split()[0]
            if state in MARKS:
                self.issues[self.now["id"] or f"typed: {self.now['title']}"][1] = state
        elif kind in ("said", "tool"):
            self.now["agent"] = agent
        colour = COLOURS.get(kind)
        line = f"[b]\\[{agent or 'plan'}][/b] {escape(text)}"
        self.query_one("#logs", RichLog).write(f"[{colour}]{line}[/]" if colour else line)

    def _draw(self):
        rows = [f"{'#' + key if key.isdigit() else 'typed'} {MARKS[state]}  {escape(title)}"
                for key, (title, state) in self.issues.items()]
        self.query_one("#issues-text", Static).update("\n".join(rows) or "No issues waiting")
        now, active = self.now, self.session.active
        rows = [f"[b]{'Issue #' + now['id'] + ': ' if now['id'] else ''}{escape(now['title'])}[/b]",
                f"Status: {now['state']}", f"Agent: {now['agent']}"]
        if active:
            rows += [f"Skill: {active.skill or 'not chosen yet'}",
                     f"Failed test runs: {active.failures} (at most {self.session.config.max_retries} retries)"]
        rows += [f"{BOXES.get(t['status'], chr(92) + '[ ]')} {escape(t['content'])}" for t in now["todos"]]
        self.query_one("#task-text", Static).update("\n".join(rows) if now["title"] else "Waiting for a task")
        box = self.query_one("#approval")
        box.set_class(self.request is not None, "waiting")
        self.query_one("#approval-text", Static).update(
            f"[b yellow]⚠ {escape(self.request['title'])}[/]\n\n{escape(self.request['detail'][:600])}\n\n"
            "[b]a[/] approve   [b]r[/] reject   [b]x[/] inspect" if self.request else "Nothing needs you right now")

    # Keys

    def action_new_task(self):
        self.push_screen(NewTask(), lambda text: self.session.submit(text) if text else None)

    def action_answer(self, decision: str):
        if self.request:
            self.request = None
            self.answers.put({"decision": decision, "note": ""})
            self._draw()

    def action_inspect(self):
        if self.request:
            self.push_screen(Inspect(f"{self.request['title']}\n\n{self.request['detail']}\n\n"
                                     "a approve   r reject   x close"))

    def action_skip(self):
        self.session.skip()
        self.action_answer("reject")   # in case it is waiting for one

    def action_logs(self):
        self.query_one(Grid).toggle_class("logs")

    async def action_leave(self):
        self.session.stop()
        self.action_answer("reject")
        self.exit()

    def on_unmount(self):
        self.session.stop()
        self.answers.put({"decision": "reject", "note": "The screen was closed"})
        self.worker.join(timeout=30)   # lets the task remove its container
        if not self.worker.is_alive():
            self.session.close()
