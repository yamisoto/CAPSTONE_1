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

`secrets.json` holds the client's logins, keyed by the credential id in the export. Never commit it.

    {"slack1": {"name": "Slack", "type": "slackApi", "data": {"accessToken": "..."}}}

## Rules

- Anything that can't be checked is "unknown", and an unknown never passes.
- A run that finishes without doing its job fails.
- Logins are sent to Slack or Google only to ask who owns them, and to the sandbox. They are not written to the report.

## Limits

- Verified login types: Slack (token or sign-in) and Google Sheets (service account or sign-in). Others come back as unknown.
- The ownership questions have been tested against a stand-in for Slack and Google, not the real services yet.
- Schedules, error workflows and real delivery are not exercised.
- When Google won't name a sheet's owner, the report only says the client can open it.
- A Google sign-in depends on the Google Cloud project behind it. List the client's project numbers in `client_google_project_numbers`, or it stays unknown.

## Tests

    pip install -e '.[dev]'
    pytest -n 3
