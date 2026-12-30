"""A short map of the repo, so agents can find files without reading them all."""
from __future__ import annotations

import ast
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

from .workspace import git, repo_files

LANGUAGES = {".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "typescript",
             ".jsx": "javascript", ".json": "json", ".md": "markdown", ".toml": "toml",
             ".yml": "yaml", ".yaml": "yaml", ".sh": "shell", ".html": "html", ".css": "css",
             ".go": "go", ".rs": "rust", ".java": "java", ".rb": "ruby", ".sql": "sql"}
JS_EXPORT = re.compile(r"^export\s+(?:default\s+)?(?:async\s+)?(?:function|class|const|let|interface|type)\s+(\w+)"
                       r"|^(?:async\s+)?(?:function|class)\s+(\w+)|^exports\.(\w+)", re.M)
OTHER_SYMBOL = re.compile(r"^\s*(?:pub\s+)?(?:public\s+)?(?:func|fn|class|def|struct|interface)\s+(\w+)", re.M)
WORD = re.compile(r"[a-z]+|\d+")


def tokens(text: str) -> int:
    """A deliberately high estimate, so the map stays under its budget."""
    return math.ceil(len(text.encode()) / 3)


def words(text: str) -> list[str]:
    split = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return [w for w in WORD.findall(split.lower()) if len(w) > 1]


def _summarize(name: str, data: bytes) -> dict:
    text = data.decode(errors="replace")
    language = LANGUAGES.get(Path(name).suffix, "text")
    symbols, about = [], ""
    if language == "python":
        try:
            tree = ast.parse(text)
            symbols = [n.name for n in tree.body
                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            about = ast.get_docstring(tree) or ""
        except (SyntaxError, ValueError):
            about = "Python that doesn't parse"
    elif language == "json":
        try:
            raw = json.loads(text)
        except ValueError:
            raw, about = None, "JSON that doesn't parse"
        if isinstance(raw, dict) and isinstance(raw.get("nodes"), list) and "connections" in raw:
            language = "n8n workflow"
            symbols = [str(n.get("name")) for n in raw["nodes"] if isinstance(n, dict)
                       and not str(n.get("type", "")).endswith("stickyNote")]
            about = str(raw.get("name", ""))
        elif isinstance(raw, dict):
            symbols = [str(k) for k in raw][:12]
    elif language in ("javascript", "typescript"):
        symbols = [next(filter(None, m)) for m in JS_EXPORT.findall(text)]
    elif language in ("go", "rust", "java", "ruby"):
        symbols = OTHER_SYMBOL.findall(text)
    if not about:
        about = next((x.strip().lstrip("#/*-<!> ").strip() for x in text.splitlines()
                      if x.strip().startswith(("#", "//", "/*", "<!--")) and not x.startswith("#!")
                      and x.strip("#/*-<!> \t")), "")
    return {"sha": hashlib.sha256(data).hexdigest(), "language": language,
            "symbols": symbols[:30], "about": " ".join(about.split())[:120]}


class RepoMap:
    def __init__(self, repo: Path, cache: Path, budget: int = 4000):
        self.repo, self.cache, self.budget = repo, cache, budget
        self.files: dict[str, dict] = {}
        self.changed: list[str] = []   # re-read this time

    def build(self) -> "RepoMap":
        head = git(self.repo, "rev-parse", "HEAD").strip()
        old = json.loads(self.cache.read_text()) if self.cache.exists() else {}
        known, stale = old.get("files", {}), None
        if old.get("head"):
            try:
                stale = {x for x in git(self.repo, "diff", "--name-only", "-z", old["head"]).split("\0") if x}
            except RuntimeError:
                stale = None   # that commit is gone, so start again
        self.files, self.changed = {}, []
        for name, data in repo_files(self.repo).items():
            # Files that were being edited last time are read again, even if git now sees no change.
            fresh = stale is not None and name in known and name not in stale and name not in old["dirty"]
            if fresh:
                self.files[name] = known[name]
            else:
                self.files[name] = _summarize(name, data)
                self.changed.append(name)
        dirty = [x for x in git(self.repo, "diff", "--name-only", "-z", "HEAD").split("\0") if x]
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(json.dumps({"head": head, "dirty": dirty, "files": self.files}))
        return self

    def render(self) -> str:
        """The most detail that fits: all of it, then no symbols, then names only, then folders."""
        head = f"# Repo map: {len(self.files)} files\n"

        def line(name, symbols, about):
            f = self.files[name]
            text = f"{name} [{f['language']}]"
            if symbols and f["symbols"]:
                text += " " + ", ".join(f["symbols"][:symbols])
            return text + (f" | {f['about'][:about]}" if about and f["about"] else "")

        for symbols, about in ((30, 120), (8, 80), (3, 40), (0, 0)):
            text = head + "\n".join(line(n, symbols, about) for n in sorted(self.files))
            if tokens(text) <= self.budget:
                return text
        folders = Counter(str(Path(n).parent) for n in self.files)
        text = head + "Too many files to list. Search for them with find_files.\n"
        for folder, count in folders.most_common():
            row = f"{folder}/ ({count} files)\n"
            if tokens(text + row) > self.budget:
                break
            text += row
        return text

    def _describe(self, name: str) -> str:
        f = self.files[name]
        return f"{name} | {f['language']} | {f['about']}"

    def by_keyword(self, query: str, k: int = 10) -> list[str]:
        wanted = set(words(query))
        docs = {n: Counter(words(n) * 2 + words(" ".join(f["symbols"])) + words(f["about"]))
                for n, f in self.files.items()}
        seen = Counter(w for d in docs.values() for w in d)
        score = {n: sum(math.log(1 + len(docs) / seen[w]) * d[w] / (d[w] + 1) for w in wanted if w in d)
                 for n, d in docs.items()}
        best = sorted((n for n in score if score[n] > 0), key=lambda n: (-score[n], n))[:k]
        return [self._describe(n) for n in best]


class CodeIndex:
    """Meaning-based search over file contents, stored in ChromaDB."""

    def __init__(self, repo: Path, client, key: str, embed=None):
        self.repo = repo
        options = {"embedding_function": embed} if embed else {}
        self.store = client.get_or_create_collection(f"code-{key}", configuration={"hnsw": {"space": "cosine"}}, **options)

    def sync(self, files: dict[str, dict]):
        have = {m["path"]: m["sha"] for m in self.store.get(include=["metadatas"])["metadatas"]}
        gone = [n for n, sha in have.items() if n not in files or files[n]["sha"] != sha]
        for name in gone:
            self.store.delete(where={"path": name})
        contents = repo_files(self.repo)
        ids, texts, tags = [], [], []
        for name, f in files.items():
            if have.get(name) == f["sha"] or name not in contents:
                continue
            rows = contents[name].decode(errors="replace").splitlines()
            for start in range(0, len(rows) or 1, 40):
                chunk = "\n".join(rows[start:start + 50])[:4000]
                if chunk.strip():
                    ids.append(f"{name}:{start}")
                    texts.append(f"{name}\n{chunk}")
                    tags.append({"path": name, "sha": f["sha"]})
        for i in range(0, len(ids), 100):
            self.store.upsert(ids=ids[i:i + 100], documents=texts[i:i + 100], metadatas=tags[i:i + 100])

    def search(self, query: str, k: int = 10) -> list[str]:
        if not self.store.count():
            return []
        hits = self.store.query(query_texts=[query], n_results=min(k * 5, self.store.count()),
                                include=["metadatas"])["metadatas"][0]
        return list(dict.fromkeys(h["path"] for h in hits))[:k]
