from __future__ import annotations

import argparse
import sys

from .config import AgentConfig
from .memory import DONE, Issue


def approve(request: dict) -> dict:
    """Asks in the terminal. With nobody there to answer, the answer is no."""
    print(f"\nAPPROVAL NEEDED: {request['title']}")
    if not sys.stdin.isatty():
        return {"decision": "reject", "note": "Nobody was there to approve it."}
    while True:
        answer = input("[a]pprove, [r]eject or [i]nspect? ").strip().lower()
        if answer in ("i", "inspect"):
            print(request["detail"])
        elif answer in ("a", "approve"):
            return {"decision": "approve", "note": ""}
        elif answer in ("r", "reject"):
            return {"decision": "reject", "note": input("Why? (optional) ").strip()}


def show(kind: str, agent: str, text: str):
    print(f"[{agent or 'plan'}] {kind}: {text}", flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="handover-agents")
    parser.add_argument("--config", default="agents.toml")
    todo = parser.add_subparsers(dest="todo", required=True)
    todo.add_parser("ui", help="watch for issues in a full-screen terminal")
    todo.add_parser("watch", help="keep looking for issues and work on them")
    one = todo.add_parser("issue", help="work on one open issue")
    one.add_argument("number", type=int)
    typed = todo.add_parser("task", help="work on a task you type in")
    typed.add_argument("text")
    args = parser.parse_args(argv)

    if args.todo == "ui":
        from .tui import CodePilot
        CodePilot(AgentConfig.load(args.config)).run()
        return 0
    from .session import Session
    session = Session(AgentConfig.load(args.config), approve, show)
    try:
        if args.todo == "watch":
            session.watch()
            return 0
        if args.todo == "issue":
            issue = next((i for i in session.github.open_issues() if i.number == args.number), None)
            if not issue:
                print(f"There is no open, unassigned issue {args.number}", file=sys.stderr)
                return 2
        else:
            issue = Issue(None, args.text.splitlines()[0][:120], args.text)
        return 0 if session.run(issue).state == DONE else 1
    except KeyboardInterrupt:
        return 130
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
