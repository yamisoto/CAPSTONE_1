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

An email address on neither side's list comes back as unknown. Add the client's own to `client_emails`.

For a workflow that answers its webhook, add `"expect_response": {"status": 200, "body_contains": "ready"}`.

`secrets.json` holds the client's logins, keyed by the credential id in the export. Never commit it.

    {"slack1": {"name": "Slack", "type": "slackApi", "data": {"accessToken": "..."}}}

## Rules

- Anything that can't be checked is "unknown", and an unknown never passes.
- A run that finishes without doing its job fails.
- Logins are sent to Slack or Google only to ask who owns them, and to the sandbox. They are not written to the report.

## How well it works

12 handovers in real n8n, 4 clean and 8 with something of the builder's left in. All 4 clean ones pass, and none of the 8 do.

| Left in the workflow | Verdict | What the report names |
|---|---|---|
| Builder's Slack login | FAIL | the login |
| Builder's Google Sheet | FAIL | the sheet |
| Builder's server, with the failure hidden | FAIL | the server |
| Failure alerts that go to the builder's channel | FAIL | the channel |
| Linked workflow not handed over | FAIL | the workflow |
| Setting left on the builder's n8n | FAIL | the setting |
| Builder's address, put together while running | FAIL | the step's address, as unknown |
| Builder's private email in an alert | INCOMPLETE | the email, as unknown |

The first pass caught 7 of the 8. It missed the private email, so any address on neither list is now flagged. The project's own author wrote these cases, and Slack, Google and the client's servers are stand-ins, so this shows which mistakes it catches, not how often it is right on real client work.

Running a workflow with the builder's access is the usual check before a handover. The Slack login, sheet, hidden server, alert channel and private email cases all finish without an error that way.

The cases are in `tests/test_evaluation.py`.

## Agents that fix it

    pip install -e '.[agents]'
    cp agents.example.toml agents.toml      # then set your repo
    export ANTHROPIC_API_KEY=... GITHUB_TOKEN=...
    handover-agents ui                      # or, without the full screen: watch, issue 42, task "Fix the alerts"

![The four panels: issues, active task, logs and approvals](docs/screen.png)

_Recorded from a test with a scripted model._

It looks for open, unassigned issues labelled `ai-assignable` every 5 minutes and takes each one to a pull request.

```mermaid
flowchart TD
    issue[GitHub issue labelled ai-assignable] --> orch[orchestrator]
    task[Task typed by you] --> orch
    orch --> explorer[repo-explorer<br>finds the files that matter]
    orch --> coder[coder<br>makes the change]
    coder --> tester[test-agent<br>adds a test, asks for the verdict]
    coder <--> box[(Locked-down container<br>no network)]
    tester --> judge{Verdict, in code<br>tests + handover check}
    judge -- fail, 3 retries at most --> coder
    judge -- pass --> pr[pr-agent<br>branch, commit]
    pr --> you{You approve}
    you --> gh[Pull request]
    memory[(Memory<br>task, sessions, lessons)] <--> orch
    skills[[Skills]] --> orch
```

Built on DeepAgents. Any model that LangChain supports can be set in `agents.toml`. The default is Claude Opus 5.6, which needs 30-day data retention on your Anthropic account.

What the model can't get around, because code decides it:

- **The verdict.** Tests and the handover check run outside the model. A pull request needs a pass on those exact files.
- **Who owns what.** The manifest is read from the original repo. Agents can't change it.
- **The workspace.** A copy of the tracked files in a container with no network and a read-only system. Files that look like secrets are never copied in.
- **Commands.** `rm -rf`, `curl`, `wget`, package installs and paths outside `/sandbox` stop and ask you. Edits to secret files are refused outright.
- **Approvals.** You are asked before a pull request to `main` or `master`, a commit of more than 5 files, `git push`, and another try after 2 failed test runs. There are 3 retries at most.
- **Spending.** 200 model calls per task at most (`max_model_calls`).

**A real one.** The first run on a live model (Claude Opus 5.6, 30 December 2026) took this issue in a private test repo: "first_name in leads.py raises IndexError when the name is empty. It should return an empty string." It got there with no failed test runs, asked for approval and opened this pull request, shortened here:

> **[CodePilot] Crash when a lead has no name**
>
> `first_name` in `leads.py` indexed `[0]` on the result of `split()`, which is an empty list when the name is empty or only whitespace, so it raised IndexError. It now returns the first part if there is one and "" otherwise.
>
> Tests: added one test for an empty name and one for a whitespace-only name. The full suite now passes (3 passed).
>
> Not handled: a None or missing name.
>
> Labels: `codepilot-generated`, `needs-review`

```diff
 def first_name(lead):
-    return lead["name"].split()[0]
+    parts = lead["name"].split()
+    return parts[0] if parts else ""
```

**A handover repair.** The same evening they took a made-up lead workflow that failed the check, because it used the builder's server and gave out the builder's email. They changed those two values to the client's and nothing else:

```diff
-        "url": "https://relay.buildco.example/enrich",
+        "url": "https://enrich.acme.example/enrich",
...
-  '. Problems? Email sam@buildco.example' }) }}"
+  '. Problems? Email ops@acme.example' }) }}"
```

The check then ran it in n8n and passed it. The pull request also warned that the first step hides its own failures.

**Context.** Agents get a repo map of 4,000 tokens at most, cached and refreshed from `git diff`. They hand each other file paths, never file contents, and find files by keyword or by meaning (ChromaDB, running on your machine).

**Skills.** Bug fix, new feature, dependency update, documentation and handover repair. The task type decides which one loads.

**Memory.** The current task, the last 3 sessions, and lessons from pull requests that were merged. The 3 closest lessons go to the coder.

Choices that differ from the usual setup: GitHub is called directly over REST, because LangChain's GitHub toolkit needs a GitHub App and has no labels or multi-file commits. Path rules run as a tool hook, because DeepAgents doesn't apply its file permissions to sandboxes that can run commands.

## Limits

- The agents have finished two small tasks with a live model: one bug fix and one handover repair, both on test projects we set up.
- Verified login types: Slack (token or sign-in) and Google Sheets (service account or sign-in). Others come back as unknown.
- The ownership questions have been tested against a stand-in for Slack and Google, not the real services yet.
- Schedules, error workflows and real delivery are not exercised.
- When Google won't name a sheet's owner, the report only says the client can open it.
- A Google sign-in depends on the Google Cloud project behind it. List the client's project numbers in `client_google_project_numbers`, or it stays unknown.

## Tests

    pip install -e '.[agents,dev]'
    pytest -n 4
