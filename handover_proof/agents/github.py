"""The few GitHub calls the agents need, over the REST API."""
from __future__ import annotations

import base64
import os

import httpx

from .memory import Issue


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, repo: str, token: str | None = None, base_url: str = "https://api.github.com"):
        token = token or os.environ.get("GITHUB_TOKEN", "")
        if not repo or not token:
            raise GitHubError("Set github_repo in the settings and GITHUB_TOKEN in your environment")
        self._http = httpx.Client(
            timeout=30,
            headers={"authorization": f"Bearer {token}", "accept": "application/vnd.github+json",
                     "x-github-api-version": "2022-11-28"})
        self._root, self._branch = f"{base_url}/repos/{repo}", ""

    def _call(self, method: str, path: str, **kwargs):
        reply = self._http.request(method, self._root + path, **kwargs)
        if reply.status_code >= 400:
            try:
                why = reply.json().get("message", "")
            except ValueError:
                why = ""
            raise GitHubError(f"GitHub said {reply.status_code} to {method} {path}: {why}")
        return reply.json() if reply.content else None

    @property
    def default_branch(self) -> str:
        if not self._branch:
            self._branch = self._call("GET", "")["default_branch"]
        return self._branch

    def open_issues(self, label: str = "") -> list[Issue]:
        found, page = [], 1
        while True:
            query = {"state": "open", "assignee": "none", "per_page": 100, "page": page}
            batch = self._call("GET", "/issues", params={**query, **({"labels": label} if label else {})})
            for raw in batch:
                if "pull_request" not in raw:
                    found.append(Issue(raw["number"], raw["title"], raw.get("body") or "",
                                       (raw.get("user") or {}).get("login", ""), raw["html_url"],
                                       [x["name"] for x in raw.get("labels", [])]))
            if len(batch) < 100:
                return found
            page += 1

    def head(self) -> str:
        return self._call("GET", f"/git/ref/heads/{self.default_branch}")["object"]["sha"]

    def changed_between(self, old: str, new: str) -> set[str]:
        if old == new:
            return set()
        data = self._call("GET", f"/compare/{old}...{new}")
        names = {f["filename"] for f in data["files"]}
        return names | {f["previous_filename"] for f in data["files"] if f.get("previous_filename")}

    def create_branch(self, name: str, sha: str):
        self._call("POST", "/git/refs", json={"ref": f"refs/heads/{name}", "sha": sha})

    def commit(self, branch: str, parent: str, changes: dict[str, bytes | None], message: str) -> str:
        entries = []
        for path, data in changes.items():
            sha = None
            if data is not None:
                sha = self._call("POST", "/git/blobs", json={
                    "content": base64.b64encode(data).decode(), "encoding": "base64"})["sha"]
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": sha})
        base = self._call("GET", f"/git/commits/{parent}")["tree"]["sha"]
        tree = self._call("POST", "/git/trees", json={"base_tree": base, "tree": entries})["sha"]
        sha = self._call("POST", "/git/commits", json={
            "message": message, "tree": tree, "parents": [parent]})["sha"]
        self._call("PATCH", f"/git/refs/heads/{branch}", json={"sha": sha})
        return sha

    def open_pull(self, branch: str, title: str, body: str, labels: list[str], reviewer: str) -> dict:
        pull = self._call("POST", "/pulls", json={
            "title": title, "body": body, "head": branch, "base": self.default_branch})
        self._call("POST", f"/issues/{pull['number']}/labels", json={"labels": labels})
        if reviewer:
            try:
                self._call("POST", f"/pulls/{pull['number']}/requested_reviewers",
                           json={"reviewers": [reviewer]})
            except GitHubError:
                pass  # the reporter may not have access, or may be the author
        return pull

    def pull(self, number: int) -> dict:
        return self._call("GET", f"/pulls/{number}")
