# Handover Proof

Checks that an n8n workflow runs without the person who built it.

1. **Ownership map.** Lists every login, web address, Google Sheet, Slack channel, linked workflow, setting and alert address, and works out who controls each one.
2. **Client-only run.** Runs the workflow in a clean n8n container that has no internet route, using only the client's logins. Outside services are mocked.
3. **Report.** Says what belongs to the client, what is still tied to the builder and what could not be checked.

## Use

Needs Python 3.11+ and Docker.

    pip install -e .
    handover-proof workflow.json --with alerts.json --manifest manifest.json --secrets secrets.json --out report.md

`--map-only` skips the Docker run. Exit codes: 0 pass, 1 fail, 2 incomplete, 3 the sandbox itself broke.

`manifest.json`:

    {
      "client_domains": ["acme.example"],
      "client_slack_teams": ["acme"],
      "client_google_projects": ["acme-prod"],
      "builder_domains": ["buildco.example"],
      "sample_input": {"name": "Dana"},
      "expect_requests": [{"host": "slack.com", "path": "chat.postMessage", "body_contains": "Dana"}]
    }

For a workflow that answers its webhook, add `"expect_response": {"status": 200, "body_contains": "ready"}`.

`secrets.json` holds the client's logins, keyed by the credential id in the export. Never commit it.

    {"slack1": {"name": "Slack", "type": "slackApi", "data": {"accessToken": "..."}}}

## Rules

- Anything that can't be checked is "unknown", and an unknown never passes.
- A run that finishes without doing its job fails.
- Logins are sent to Slack or Google only to ask who owns them, and to the sandbox. They are not written to the report.

## Agents that fix it

    pip install -e '.[agents]'
    cp agents.example.toml agents.toml      # then set your repo
    export ANTHROPIC_API_KEY=... GITHUB_TOKEN=...
    handover-agents ui                      # or, without the full screen: watch, issue 42, task "Fix the alerts"

![The four panels: issues, active task, logs and approvals](docs/screen.png)

_Recorded from a test with a scripted model._

It looks for open, unassigned issues labelled `ai-assignable` every 5 minutes and takes each one to a pull request.

    orchestrator ── repo-explorer    finds the files that matter
        │────────── coder            makes the change in a locked-down container
        │             └─ test-agent  adds a test and asks for the verdict
        └────────── pr-agent         branch, commit, pull request

Built on DeepAgents. Any model that LangChain supports can be set in `agents.toml`. The default is Claude Opus 5.6, which needs 30-day data retention on your Anthropic account.

What the model can't get around, because code decides it:

- **The verdict.** Tests and the handover check run outside the model. A pull request needs a pass on those exact files.
- **Who owns what.** The manifest is read from the original repo. Agents can't change it.
- **The workspace.** A copy of the tracked files in a container with no network and a read-only system. Files that look like secrets are never copied in.
- **Commands.** `rm -rf`, `curl`, `wget`, package installs and paths outside `/sandbox` stop and ask you. Edits to secret files are refused outright.
- **Approvals.** You are asked before a pull request to `main` or `master`, a commit of more than 5 files, `git push`, and another try after 2 failed test runs. There are 3 retries at most.
- **Spending.** 200 model calls per task at most (`max_model_calls`).

**Context.** Agents get a repo map of 4,000 tokens at most, cached and refreshed from `git diff`. They hand each other file paths, never file contents, and find files by keyword or by meaning (ChromaDB, running on your machine).

**Skills.** Bug fix, new feature, dependency update, documentation and handover repair. The task type decides which one loads.

**Memory.** The current task, the last 3 sessions, and lessons from pull requests that were merged. The 3 closest lessons go to the coder.

Choices that differ from the usual setup: GitHub is called directly over REST, because LangChain's GitHub toolkit needs a GitHub App and has no labels or multi-file commits. Path rules run as a tool hook, because DeepAgents doesn't apply its file permissions to sandboxes that can run commands.

## Limits

- The agents have been tested with a scripted model and a pretend GitHub. They have not solved a task with a live model yet.

- Verified login types: Slack (token or sign-in) and Google Sheets (service account or sign-in). Others come back as unknown.
- The ownership questions have been tested against a stand-in for Slack and Google, not the real services yet.
- Schedules, error workflows and real delivery are not exercised.
- When Google won't name a sheet's owner, the report only says the client can open it.
- A Google sign-in depends on the Google Cloud project behind it. List the client's project numbers in `client_google_project_numbers`, or it stays unknown.

## Tests

    pip install -e '.[agents,dev]'
    pytest -n 4
