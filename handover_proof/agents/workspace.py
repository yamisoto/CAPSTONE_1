"""A locked-down copy of the repo where the agents work."""
from __future__ import annotations

import difflib
import hashlib
import io
import json
import subprocess
import tarfile
import uuid
from pathlib import Path

from deepagents.backends.protocol import ExecuteResponse, FileDownloadResponse, FileUploadResponse
from deepagents.backends.sandbox import BaseSandbox

from .guardrails import is_secret_file

# The last two are where DeepAgents parks long outputs and summarised history.
SCRATCH = ("sandbox", "working", "tmp", "large_tool_results", "conversation_history")
MAX_FILE = 1_000_000
MAX_OUTPUT = 100_000


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()[-300:]}")
    return done.stdout


def repo_files(repo: Path) -> dict[str, bytes]:
    """Tracked text files. Secret files, links, binaries and very large files are left out."""
    found = {}
    for name in git(repo, "ls-files", "-z").split("\0"):
        path = repo / name
        if not name or is_secret_file(name) or path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size > MAX_FILE:
            continue
        data = path.read_bytes()
        if b"\0" not in data[:8000]:
            found[name] = data
    return found


class Workspace(BaseSandbox):
    """A container with no network, a read-only system and only /sandbox, /working and /tmp."""

    def __init__(self, files: dict[str, bytes], image: str):
        self.original = dict(files)
        self.image = image
        self.name = "hp-agent-" + uuid.uuid4().hex[:10]
        self._build()
        self._docker("run", "-d", "--name", self.name, "--network", "none", "--read-only",
                     "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                     "--pids-limit", "256", "--memory", "1g", "--cpus", "2", "--user", "1000:1000",
                     *[x for d in SCRATCH
                       for x in ("--tmpfs", f"/{d}:rw,size=256m,uid=1000,gid=1000,mode=755")],
                     "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp", "-w", "/sandbox",
                     image, "sleep", "infinity")
        self.upload_files([(f"/sandbox/{name}", data) for name, data in files.items()])

    @staticmethod
    def _docker(*args, data: bytes | None = None, timeout=60, check=True):
        done = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout)
        if check and done.returncode:
            raise RuntimeError(f"docker {args[0]} failed: {done.stderr.decode()[-400:]}")
        return done

    def _build(self):
        if self._docker("image", "inspect", self.image, check=False).returncode:
            self._docker("build", "-t", self.image, str(Path(__file__).parent), timeout=600)

    @property
    def id(self) -> str:
        return self.name

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        seconds = min(timeout or 120, 600)
        # The limit is inside the container too, so a stuck command can't outlive the call.
        done = self._docker("exec", self.name, "timeout", "-k", "5", str(seconds), "sh", "-c", command,
                            timeout=seconds + 30, check=False)
        out = (done.stdout + done.stderr).decode(errors="replace")
        if done.returncode == 124:
            out += f"\nStopped after {seconds} seconds"
        return ExecuteResponse(out[:MAX_OUTPUT], done.returncode, len(out) > MAX_OUTPUT)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        if not files:
            return []
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for path, data in files:
                info = tarfile.TarInfo(path.lstrip("/"))
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))
        done = self._docker("exec", "-i", self.name, "tar", "x", "-C", "/", "--no-same-owner",
                            "--no-overwrite-dir", data=buffer.getvalue(), check=False)
        error = done.stderr.decode()[-300:] if done.returncode else None
        return [FileUploadResponse(path=path, error=error) for path, _ in files]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        out = []
        for path in paths:
            done = self._docker("exec", self.name, "cat", "--", path, check=False)
            out.append(FileDownloadResponse(path=path, content=done.stdout) if not done.returncode
                       else FileDownloadResponse(path=path, error="file_not_found"))
        return out

    def current(self) -> dict[str, bytes]:
        """What is in /sandbox now, leaving out caches, links and secret files."""
        done = self._docker("exec", self.name, "tar", "c", "-C", "/sandbox",
                            "--exclude=__pycache__", "--exclude=.pytest_cache", "--exclude=.git", ".")
        files = {}
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
            for item in tar:
                name = item.name.removeprefix("./")
                if item.isfile() and not is_secret_file(name):
                    files[name] = tar.extractfile(item).read()
        return files

    def changes(self) -> dict[str, bytes | None]:
        """Changed files and their new content. None means deleted."""
        now = self.current()
        changed: dict[str, bytes | None] = {n: d for n, d in now.items() if self.original.get(n) != d}
        changed.update({n: None for n in self.original if n not in now})
        return dict(sorted(changed.items()))

    def diff(self) -> str:
        parts = []
        for name, data in self.changes().items():
            old = self.original.get(name, b"").decode(errors="replace").splitlines(keepends=True)
            new = (data or b"").decode(errors="replace").splitlines(keepends=True)
            before = f"a/{name}" if name in self.original else "/dev/null"
            after = f"b/{name}" if data is not None else "/dev/null"
            lines = [x if x.endswith("\n") else x + "\n\\ No newline at end of file\n"
                     for x in difflib.unified_diff(old, new, before, after)]
            parts.append("".join(lines))
        return "".join(parts)

    def fingerprint(self) -> str:
        """Ties a test result to the exact files it was run on."""
        shape = [(n, None if d is None else hashlib.sha256(d).hexdigest())
                 for n, d in self.changes().items()]
        return hashlib.sha256(json.dumps(shape).encode()).hexdigest()

    def close(self):
        self._docker("rm", "-f", self.name, check=False)
