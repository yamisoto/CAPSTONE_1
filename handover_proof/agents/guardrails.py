"""Rules that hold whatever the model decides. They run in code, before the tool does."""
from __future__ import annotations

import fnmatch
import posixpath
import re
import shlex
from collections.abc import Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.types import interrupt

SECRET_FILES = (".env", ".env.*", "*.secret", "*.pem", "*.key", "*credentials*", "secrets*.json")
READABLE = ("/sandbox", "/working", "/large_tool_results", "/tmp", "/usr", "/bin", "/dev/null", "/dev/stdout", "/dev/stderr")
INSTALLS = re.compile(
    r"\b(?:pip[\d.]*|uv\s+pip|pipx|conda|poetry|npm|yarn|pnpm|apt(?:-get)?|gem|cargo)\s+"
    r"(?:\S+\s+)*?(?:install|add|i|ci)\b")
DOWNLOADS = re.compile(r"(?<![\w.-])(?:curl|wget)(?![\w-])")
# Also a search for one, such as https?://[^"\s]+
WEB_ADDRESS = re.compile(r"https?\??://(?!/)[^\s=:,;|&<>()]*")
RM = re.compile(r"(?<![\w-])rm\s+((?:-{1,2}[\w-]+\s+)+)")
SENSITIVE = {"execute", "write_file", "edit_file", "delete", "delete_file"}


def is_secret_file(path: str) -> bool:
    name = posixpath.basename(path.rstrip("/")).lower()
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_FILES)


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _recursive_force(command: str) -> bool:
    for flags in RM.findall(command):
        words = flags.split()
        short = "".join(w[1:] for w in words if not w.startswith("--")).lower()
        if ("r" in short or "--recursive" in words) and ("f" in short or "--force" in words):
            return True
    return False


def command_problem(command: str) -> str:
    """Why this shell command is not allowed, or an empty string."""
    if _recursive_force(command):
        return "It deletes files recursively without asking"
    if DOWNLOADS.search(command):
        return "It downloads from the network"
    if INSTALLS.search(command):
        return "It installs packages from the network"
    try:
        words = shlex.split(command, comments=False)
    except ValueError:
        return "It can't be read safely because its quotes don't match"
    for word in words:
        # The //host/page in a web address is not a path on this machine. One with .. in it still counts.
        word = WEB_ADDRESS.sub(lambda m: m.group() if ".." in m.group() else "", word)
        for part in re.split(r"[=:,;|&<>()\s]+", word):
            if part.startswith(("~", "$HOME", "${HOME")):
                return f"It uses a path outside /sandbox: {part}"
            if not (part.startswith("/") or ".." in part.split("/")):
                path = part
            else:
                path = posixpath.normpath(posixpath.join("/sandbox", part))
                if not any(_inside(path, root) for root in READABLE):
                    return f"It uses a path outside /sandbox: {part}"
            if is_secret_file(path):
                return f"It touches a secret file: {part}"
    return ""


def write_problem(path: str, protected: set[str] = frozenset()) -> str:
    """Why this file may not be changed, or an empty string."""
    full = posixpath.normpath(posixpath.join("/sandbox", path))
    if not full.startswith("/sandbox/"):
        return "It is outside /sandbox"
    if is_secret_file(full):
        return "Secret files are never edited"
    if full.removeprefix("/sandbox/") in protected:
        return "This file says who owns what, so only a person may change it"
    return ""


def ask(kind: str, title: str, plain: str, detail: str) -> tuple[bool, str]:
    """Stops the run until a person answers. Returns approved and their note.

    `plain` comes first and says what yes and no lead to, for someone who doesn't read code."""
    answer = interrupt({"kind": kind, "title": title, "detail": f"{plain}\n\n{detail}"})
    return answer.get("decision") == "approve", answer.get("note", "")


class Guardrails(AgentMiddleware):
    """Checks every shell command and file change made by an agent."""

    def __init__(self, agent: str, protected: set[str], on_block: Callable[[str, str, str], None]):
        super().__init__()
        self.agent, self.protected, self.on_block = agent, protected, on_block

    def _refuse(self, request, target: str, why: str, extra: str) -> ToolMessage:
        self.on_block(self.agent, target, why)
        return ToolMessage(f"BLOCKED: {why}. {extra}", tool_call_id=request.tool_call["id"],
                           name=request.tool_call["name"], status="error")

    def wrap_tool_call(self, request, handler):
        name, args = request.tool_call["name"], request.tool_call["args"]
        if name not in SENSITIVE:
            return handler(request)
        if name == "execute":
            command = str(args.get("command", ""))
            why = command_problem(command)
            if why:
                approved, note = ask("blocked_command", f"{self.agent} wants to run a blocked command",
                                     f"{why}. If you approve, it runs once in the locked-down container, which "
                                     "has no network and only a copy of your code. If you reject, the agent "
                                     "looks for another way.", f"The command:\n{command}")
                if not approved:
                    return self._refuse(request, command, why, f"A person said no. {note}".strip())
            elif re.search(r"\bgit\b.*\bpush\b", command):
                approved, note = ask("git_push", f"{self.agent} wants to push to a remote",
                                     "Pushing sends commits out of the container. It has no network, so this "
                                     "should fail even if you approve.", f"The command:\n{command}")
                if not approved:
                    return self._refuse(request, command, "A person said no to git push", note)
            return handler(request)
        path = str(args.get("file_path") or args.get("path") or "")
        why = write_problem(path, self.protected)
        if why:
            # No approval can unlock these, so there is nothing to ask.
            return self._refuse(request, path, why, "Leave that file alone and find another way, or stop "
                                "and say what a person needs to change.")
        return handler(request)


class NoFileDumps(AgentMiddleware):
    """Keeps file contents out of handoffs. Subagents get paths and read what they need."""

    def __init__(self, limit: int = 3000):
        super().__init__()
        self.limit = limit

    def wrap_tool_call(self, request, handler):
        if request.tool_call["name"] == "task":
            text = str(request.tool_call["args"].get("description", ""))
            if "```" in text or len(text) > self.limit:
                return ToolMessage("Not sent. Give file paths, not file contents, and keep it short.",
                                   tool_call_id=request.tool_call["id"], name="task", status="error")
        return handler(request)
