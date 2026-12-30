"""The screen, driven by key presses. Real sandbox, scripted model, pretend GitHub."""
import asyncio
import os
import shutil

import pytest
from agent_kit import PretendGitHub, Scripted, call, make_repo, start
from test_agent_parts import Embed
from test_agent_runs import EXPLORE, FIX, LEAD, PUBLISH, TEST
from textual.widgets import RichLog

from handover_proof.agents.config import AgentConfig
from handover_proof.agents.github import GitHub
from handover_proof.agents.tui import CodePilot, Inspect

pytestmark = pytest.mark.skipif(not shutil.which("docker"), reason="needs Docker")
BLOCKED = call("execute", command="curl https://x.example")


@pytest.fixture
def drive(tmp_path):
    hub = PretendGitHub()

    def go(steps, issue=True, coder=None):
        if issue:
            hub.add_issue(42, "Crash when the lead has no name", "It fails")
        config = AgentConfig(str(make_repo(tmp_path / "r")), "acme/flows", state_dir=str(tmp_path / "s"))
        script = {"orchestrator": LEAD, "explorer": EXPLORE, "tester": TEST, "publisher": PUBLISH,
                  "coder": coder or [BLOCKED, FIX, start("test-agent"), "Fixed."]}
        app = CodePilot(config, model=Scripted(script={k: list(v) for k, v in script.items()}, seen=[]),
                        github=GitHub("acme/flows", "t", hub.url), embed=Embed())

        async def main():
            async with app.run_test(size=(130, 40)) as pilot:
                async def until(check):
                    for _ in range(300):
                        await pilot.pause(0.1)
                        if check():
                            return
                    raise AssertionError(f"never happened. {app.now} {app.request}")
                await steps(app, pilot, until)
        asyncio.run(main())
        return hub
    yield go
    hub.server.shutdown()


def text(app, name):
    return str(app.query_one(f"#{name}-text").render())


def test_issue_to_pull_request_with_approvals(drive):
    async def steps(app, pilot, until):
        await until(lambda: app.request)
        assert "blocked command" in text(app, "approval") and "curl" in text(app, "approval")
        assert text(app, "approval").index("If you reject") < text(app, "approval").index("The command:")
        assert "in progress" in text(app, "issues") and "IMPLEMENTING" in text(app, "task")
        assert "bug_fix_skill" in text(app, "task") and "Fix it" in text(app, "task")
        await pilot.press("r")
        await until(lambda: app.request)
        assert "Open a pull request to main" in text(app, "approval")
        if folder := os.environ.get("SCREENSHOT_DIR"):
            app.save_screenshot("tui.svg", folder)
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, Inspect) and "+++ b/leads.py" in app.screen.text
        await pilot.press("a")     # answers from the full view too
        await until(lambda: app.now["state"] == "DONE")
        assert "#42 ✓ done" in text(app, "issues")
        log = "\n".join(line.text for line in app.query_one(RichLog).lines)
        assert "[repo-explorer]" in log and "[coder]" in log and "[test-agent]" in log
        await pilot.press("l")
        assert not app.query_one("#issues").display
    assert drive(steps).pulls


def test_typed_task(drive):
    async def steps(app, pilot, until):
        await pilot.press("i", *"Fix it", "enter")
        await until(lambda: app.request)
        assert "typed ◐ in progress  Fix it" in text(app, "issues")
        await pilot.press("a")
        await until(lambda: app.now["state"] == "DONE")
    hub = drive(steps, issue=False, coder=[FIX, start("test-agent"), "Fixed."])
    assert hub.pulls[100]["head"].startswith("codepilot/task-") and "Closes" not in hub.commits["C1"]["message"]


def test_skip_while_waiting(drive):
    async def steps(app, pilot, until):
        await until(lambda: app.request)
        await pilot.press("s")
        await until(lambda: app.now["state"] == "SKIPPED")
        assert "skipped" in text(app, "issues")
    assert not drive(steps).pulls


def test_quitting_leaves_the_issue_for_next_time(drive):
    from handover_proof.agents.memory import Episodes
    seen = {}

    async def steps(app, pilot, until):
        await until(lambda: app.request)
        seen["config"] = app.session.config
        await pilot.press("q")
    drive(steps)
    past = Episodes(seen["config"].state / "sessions.sqlite", seen["config"].repo_key)
    assert past.recently_failed() == set()
    past.close()
