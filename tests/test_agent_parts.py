"""The agents' rules, map, skills and memory. No Docker and no model needed."""
import json

import chromadb
import pytest
from agent_kit import embed_words, make_repo, save
from chromadb import EmbeddingFunction

from handover_proof.agents import skills
from handover_proof.agents.config import AgentConfig
from handover_proof.agents.guardrails import command_problem, write_problem
from handover_proof.agents.memory import DONE, FAILED, IMPLEMENTING, Episodes, Issue, Lessons, TaskMemory
from handover_proof.agents.repomap import CodeIndex, RepoMap, tokens


class Embed(EmbeddingFunction):
    def __init__(self):
        pass

    def __call__(self, input):
        return embed_words(input)


@pytest.mark.parametrize("command", [
    "rm -rf build", "rm -fr .", "rm -r -f x", "rm --recursive --force x", "cd a && rm -Rf b",
    "curl https://x.example", "echo hi | wget -i -", "pip install requests", "python -m pip install -q x",
    "pip3 install x", "uv pip install x", "npm install", "cat /etc/passwd", "ls ../../etc", "cat ~/.ssh/id",
    "cat $HOME/x", "echo x > /root/y", "echo A=1 > .env", "cat certs/server.pem", "python x.py --out=/etc/z",
    "echo 'unclosed", "cat https:///etc/passwd", "cat http://x.example/../../etc/passwd",
    "x=https://a.example;cat /etc/passwd", "python x.py https://a.example,/etc/passwd", "cat //etc/passwd",
    "cat 'https://'/etc/passwd", "grep 'https?://' /etc/passwd"])
def test_dangerous_commands_are_blocked(command):
    assert command_problem(command)


@pytest.mark.parametrize("command", [
    "python -m pytest -q", "ls /sandbox/src", "rm old.txt", "grep -rn 'def ' .", "python leads.py > /dev/null",
    "cat /working/repo_map.md", "sed -n 1,20p src/a.py", "python -c 'print(1/2)'", "cd /sandbox && ls",
    "grep -c https://relay.buildco.example/enrich workflow.json",
    "python - <<'E'\nassert 'https://relay.buildco.example/enrich' not in open('workflow.json').read()\nE",
    """python3 - <<'E'\nimport re\nre.findall(r'https?://[^"\\s]+|[\\w.]+@[\\w.]+', open('workflow.json').read())\nE""",
    "grep -oE 'https?://([^/ ]+)' workflow.json", "python -c \"print('x'.startswith('https://'))\""])
def test_normal_commands_run(command):
    assert command_problem(command) == ""


@pytest.mark.parametrize("path", ["/sandbox/.env", "/sandbox/.env.local", "a.secret", "/sandbox/k/x.pem", "x.key",
                                  "/sandbox/my-credentials.json", "/etc/passwd", "/sandbox/../etc/x",
                                  "/working/repo_map.md", "/sandbox/manifest.json", "/sandbox/a/../manifest.json"])
def test_files_that_may_not_be_written(path):
    assert write_problem(path, {"manifest.json"})


def test_normal_files_may_be_written():
    assert write_problem("/sandbox/src/keys.py", {"manifest.json"}) == ""


def test_map_describes_files_and_leaves_secrets_out(tmp_path):
    flow = {"name": "Lead intake", "nodes": [{"name": "Tell sales", "type": "slack"}], "connections": {}}
    repo = make_repo(tmp_path / "r", {"flow.json": json.dumps(flow)})
    text = RepoMap(repo, tmp_path / "m.json").build().render()
    assert "leads.py [python] first_name | Cleans up incoming leads." in text
    assert "flow.json [n8n workflow] Tell sales | Lead intake" in text
    assert ".env" not in text


@pytest.mark.parametrize("count", [40, 400, 3000])
def test_map_stays_in_budget(tmp_path, count):
    body = '"""Does one thing with many words to describe it."""\n' + "".join(f"def f{i}(): pass\n" for i in range(9))
    repo = make_repo(tmp_path / "r", {f"pkg{i % 50}/module_number_{i}.py": body for i in range(count)})
    text = RepoMap(repo, tmp_path / "m.json", 4000).build().render()
    assert tokens(text) <= 4000 and f"{count + 3} files" in text


def test_map_rereads_only_what_changed(tmp_path):
    repo, cache = make_repo(tmp_path / "r"), tmp_path / "m.json"
    assert len(RepoMap(repo, cache).build().changed) == 3
    assert RepoMap(repo, cache).build().changed == []
    (repo / "leads.py").write_text("def last_name(): pass\n")
    assert RepoMap(repo, cache).build().changed == ["leads.py"]
    save(repo)
    assert "last_name" in RepoMap(repo, cache).build().render()
    (repo / "leads.py").write_text("def temporary(): pass\n")
    RepoMap(repo, cache).build()
    (repo / "leads.py").write_text("def last_name(): pass\n")     # edit undone, so git sees no change
    assert "last_name" in RepoMap(repo, cache).build().render()


def test_both_searches_find_the_file(tmp_path):
    repo = make_repo(tmp_path / "r", {"billing.py": '"""Refund totals."""\ndef refund(order): return -order\n'})
    found = RepoMap(repo, tmp_path / "m.json").build()
    assert found.by_keyword("refund is wrong")[0].startswith("billing.py")
    index = CodeIndex(repo, chromadb.EphemeralClient(), tmp_path.name, Embed())
    index.sync(found.files)
    assert index.search("refund order")[0] == "billing.py"
    (repo / "billing.py").unlink()
    save(repo)
    index.sync(RepoMap(repo, tmp_path / "m.json").build().files)
    assert "billing.py" not in index.search("refund order")


def test_every_task_type_has_a_full_skill():
    assert {t: skills.load(t).name for t in skills.BY_TYPE} == {
        "bug_fix": "bug_fix_skill", "feature_addition": "feature_addition_skill",
        "dependency_update": "dependency_update_skill", "documentation": "documentation_skill",
        "config_change": "handover_repair_skill"}
    for skill in skills.SKILLS.values():
        assert skill.instructions and skill.workflow_steps and skill.example_prompts and skill.forbidden_actions


def test_states_only_move_forward():
    task = TaskMemory(Issue(1, "x"))
    with pytest.raises(ValueError):
        task.move(IMPLEMENTING)
    with pytest.raises(ValueError):
        task.move(DONE)


def test_failed_issues_are_remembered_for_three_sessions(tmp_path):
    def session(outcome=None, number=7):
        s = Episodes(tmp_path / "s.sqlite", "repo")
        failed = s.recently_failed()
        if outcome:
            s.record(TaskMemory(Issue(number, "x"), state=outcome))
        s.close()
        return failed
    assert session(FAILED) == set()
    assert session(DONE, 8) == {7}
    assert session(DONE, 9) == {7}
    assert session(DONE, 10) == {7}
    assert session() == set()


def test_lessons_prefer_the_same_kind_of_task_and_stay_in_their_repo():
    client = chromadb.EphemeralClient()
    mine, other = Lessons(client, "mine", Embed()), Lessons(client, "other", Embed())
    for i, kind in enumerate(["bug_fix", "documentation", "bug_fix", "bug_fix"]):
        mine.learn({"title": f"refund total {i}", "files": ["a.py"], "approach": "rounding", "pr": i, "type": kind})
    other.learn({"title": "refund total", "files": [], "approach": "secret plan", "pr": 1, "type": "bug_fix"})
    found = mine.similar("refund total", "bug_fix")
    assert len(found) == 3 and not any("secret plan" in x or "total 1" in x for x in found)


def test_settings_refuse_logins_inside_the_repo(tmp_path):
    path = tmp_path / "agents.toml"
    path.write_text(f'repo_path = "{tmp_path}"\n[handover]\nworkflow = "f"\nmanifest = "m"\n'
                    f'secrets = "{tmp_path}/secrets.json"\n')
    with pytest.raises(ValueError, match="outside the repo"):
        AgentConfig.load(path)


def test_what_is_sent_to_claude(monkeypatch):
    """Claude Opus 5.6 rejects forced tools, thinking budgets and sampling settings, so none may be sent."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from handover_proof.agents.config import build_model
    got = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            got.update(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            got["betas"] = self.headers.get("anthropic-beta", "")
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"{}")
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(Exception):
        build_model(AgentConfig(".")).invoke("hi")
    server.shutdown()
    assert got["model"] == "claude-opus-5-6" and got["output_config"] == {"effort": "medium"}
    assert got["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in got["betas"]
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & set(got)
    assert got.get("thinking", {"type": "adaptive"})["type"] == "adaptive"


def test_real_embeddings_match_by_meaning(tmp_path):
    """Uses ChromaDB's own model, which it downloads once (about 80 MB)."""
    repo = make_repo(tmp_path / "r", {"billing.py": "def refund(order):\n    '''Give a customer their money back'''\n"})
    index = CodeIndex(repo, chromadb.EphemeralClient(), "real-" + tmp_path.name)
    try:
        index.sync(RepoMap(repo, tmp_path / "m.json").build().files)
    except (OSError, ValueError) as exc:
        pytest.skip(f"the embedding model could not be downloaded: {exc}")
    assert index.search("reimburse a shopper")[0] == "billing.py"
