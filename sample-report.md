# Handover report: Lead intake

**FAIL.** This workflow is not ready to hand over.

## Test runs

**With the builder's access:** finished, 6 outside requests, all mocked

**With the client's access only:** failed at "Tell sales". n8n refused to turn it on. Cannot publish workflow: Credential "Slack" no longer exists. Update the node to use a different credential.

## Still tied to the builder

| What | Name | Why | Used in |
|---|---|---|---|
| Login | Slack | Slack says it belongs to workspace 'buildco', not the client's | Lead intake > Tell sales; Failure alerts > Alert |
| Email address | sam@buildco.example | The builder's address | Failure alerts > Alert |

## Could not be checked

| What | Name | Why | Used in |
|---|---|---|---|
| Slack channel | C0ACME | Can't be checked without a client login | Lead intake > Tell sales; Failure alerts > Alert |

## Belongs to the client or within their reach

| What | Name | Why | Used in |
|---|---|---|---|
| Web address | crm.acme.example | On the client's domain | Lead intake > Save to CRM |
| Login | Google | Service account lives in the client's project 'acme-prod' | Lead intake > Read owners |
| Google Sheet | sheet-acme | The client's Google login can open it (this doesn't prove who owns the file) | Lead intake > Read owners |
| Linked workflow | alerts0000000001 | Included in the handover | Lead intake > error workflow setting |

## Not tested

- Outside services were mocked, so real delivery was not tested
- The error workflow was checked for ownership but not triggered
