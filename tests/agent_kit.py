"""A pretend GitHub, a scripted model and a tiny repo, so the agents can be tested without paying for one."""
import base64
import hashlib
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

ROLES = {"You run a small team": "orchestrator", "You find the files": "explorer", "You make the change": "coder",
         "You check a change": "tester", "You publish": "publisher"}


def call(name, **args):
    return {"name": name, "args": args}


def start(agent, text="Go ahead"):
    return call("task", subagent_type=agent, description=text)


class Scripted(BaseChatModel):
    """Each role plays its own list of steps: a tool call, a list of them, or closing text."""
    script: dict
    seen: list = []

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **_):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **_):
        role = next(r for text, r in ROLES.items() if text in messages[0].text)
        self.seen.append((role, [m.text for m in messages]))
        step = self.script[role].pop(0) if self.script.get(role) else "Done."
        calls = step if isinstance(step, list) else [step] if isinstance(step, dict) else []
        message = AIMessage("" if calls else step, tool_calls=[
            {**c, "id": f"{role}-{len(self.seen)}-{i}"} for i, c in enumerate(calls)])
        return ChatResult(generations=[ChatGeneration(message=message)])


class PretendGitHub:
    def __init__(self):
        self.issues, self.pulls, self.refs, self.blobs = [], {}, {"main": "BASE"}, {}
        self.trees, self.commits, self.drift = {}, {"BASE": {"tree": "T0"}}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def go(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                url = urlparse(self.path)
                status, out = fake.reply(self.command, url.path.removeprefix("/repos/acme/flows"),
                                         parse_qs(url.query), json.loads(raw or b"{}"))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(out).encode())
            do_GET = do_POST = do_PATCH = go

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add_issue(self, number, title, body="", labels=("ai-assignable",)):
        self.issues.append({"number": number, "title": title, "body": body, "user": {"login": "dana"},
                            "html_url": f"https://github.com/acme/flows/issues/{number}",
                            "labels": [{"name": x} for x in labels]})

    def reply(self, method, path, query, data):
        last = path.rsplit("/", 1)[-1]
        if path == "":
            return 200, {"default_branch": "main"}
        if path == "/issues":
            want = query.get("labels", [""])[0]
            return 200, [i for i in self.issues if not want or want in [x["name"] for x in i["labels"]]]
        if path.startswith("/git/ref/heads/"):
            return 200, {"object": {"sha": self.refs[last]}}
        if path.startswith("/compare/"):
            return 200, {"files": [{"filename": f} for f in self.drift]}
        if path == "/git/refs":
            self.refs[data["ref"].removeprefix("refs/heads/")] = data["sha"]
            return 201, {}
        if path.startswith("/git/refs/heads/"):
            self.refs[path.removeprefix("/git/refs/heads/")] = data["sha"]
            return 200, {}
        if path == "/git/blobs":
            sha = hashlib.sha1(data["content"].encode()).hexdigest()
            self.blobs[sha] = base64.b64decode(data["content"])
            return 201, {"sha": sha}
        if path == "/git/trees":
            self.trees["T1"] = {e["path"]: e["sha"] and self.blobs[e["sha"]].decode() for e in data["tree"]}
            return 201, {"sha": "T1"}
        if path == "/git/commits":
            self.commits["C1"] = data
            return 201, {"sha": "C1"}
        if path.startswith("/git/commits/"):
            return 200, {"tree": {"sha": self.commits[last]["tree"]}}
        if path == "/pulls":
            number = 100 + len(self.pulls)
            self.pulls[number] = {**data, "number": number, "state": "open", "merged": False, "mergeable": True,
                                  "html_url": f"https://github.com/acme/flows/pull/{number}"}
            return 201, self.pulls[number]
        if path.endswith("/labels"):
            self.pulls[int(path.split("/")[2])]["labels"] = data["labels"]
            return 200, []
        if path.endswith("/requested_reviewers"):
            self.pulls[int(path.split("/")[2])]["reviewers"] = data["reviewers"]
            return 201, {}
        return 200, self.pulls[int(last)]


FILES = {
    "leads.py": '"""Cleans up incoming leads."""\n\n\ndef first_name(lead):\n    return lead["name"].split()[0]\n',
    "test_leads.py": 'from leads import first_name\n\n\ndef test_first_name():\n    assert first_name({"name": "Dana Lee"}) == "Dana"\n',
    "README.md": "# Lead automations\n",
    ".env": "SLACK_TOKEN=do-not-copy-me\n",
}


def make_repo(folder, extra=None):
    for name, text in {**FILES, **(extra or {})}.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    save(folder)
    return folder


def save(folder):
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    if not (folder / ".git").exists():
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "add", "-A", "-f"], check=True)
    subprocess.run(["git", "-C", str(folder), *who, "commit", "-q", "-m", "x"], check=True)


def embed_words(texts):
    """A small stand-in for real embeddings: hashed word counts."""
    out = []
    for text in texts:
        row = [0.01] * 64
        for word in "".join(c if c.isalnum() else " " for c in text.lower()).split():
            row[int(hashlib.md5(word.encode()).hexdigest(), 16) % 64] += 1
        out.append(row)
    return out
