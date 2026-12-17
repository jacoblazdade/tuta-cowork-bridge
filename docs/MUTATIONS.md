# Changing the mailbox: what exists and what is designed

Status: the network service is read-only by default and nothing in this document is switched on
by installing it. Sections marked **designed** describe work that is not implemented.

## What exists today

Opt-in MCP tools in three groups (`src/tuta_cowork_bridge/write.py`), off unless listed:

| Group | Tools |
|---|---|
| `organize` | `move_emails`, `trash_emails`, `restore_emails`, `mark_emails` |
| `folders` | `create_folder`, `rename_folder`, `label_emails` |
| `send` | `send_email` |

Safeguards already enforced in the bridge, whatever a client asks:

- **Permissions:** `TCB_WRITE_TOOLS` names the groups. `TCB_HTTP_WRITE_TOOLS`, when set, replaces
  it for the network service, so stdio and HTTP clients can differ. Tools outside the configured
  groups are not registered, and the HTTP guard rejects their names before the MCP layer.
- **No permanent deletion:** "delete" moves to Trash; `restore_emails` returns each message to the
  folder it came from, taken from the audit log.
- **Limits:** 50 emails per call, `TCB_DAILY_WRITE_LIMIT` emails per day, `TCB_DAILY_SEND_LIMIT`
  sends per day.
- **Sending:** recipients must match `TCB_SEND_ALLOWLIST` (default: your own address only), at
  most 10 recipients, plain text, no BCC, no attachments, and no automatic retry after a network
  error, because the first attempt may have been delivered.
- **Validation:** ids, folder references, subject and body sizes and addresses are checked before
  any request to Tuta.
- **Audit:** every change appends one JSON line to `TCB_AUDIT_FILE` with action, time, message
  ids, folder ids, counts and recipient domains. Subjects, bodies and full addresses are never
  written.

Not available: draft creation, dry runs, idempotency keys, per-client keys, any mutation over
REST.

## Designed, not implemented

### Permissions

- A fourth group, `drafts`, containing only `create_draft`. An automation that may prepare mail
  gets `drafts` without `send`.
- Named API keys with their own groups, for example `TCB_API_KEY_N8N` with no groups and
  `TCB_API_KEY_APP` with `organize,drafts`. The guard resolves the presented key to a client
  name; the tool allowlist is evaluated per request, and the name goes into the audit event.
  Today there is one key and one set of groups for the whole network service.
- The effective set stays the intersection of the transport's groups and the key's groups, so
  `TCB_HTTP_WRITE_TOOLS=` keeps overriding everything.

### Dry run

Every mutating tool takes `dry_run: bool`. A dry run performs all validation and all reads
(resolve the folder, load the messages, check the allowlist and the daily limits) and returns the
result the real call would return, with `"dry_run": true` and `would_*` counts, without making a
write request to Tuta and without consuming a daily limit. It is recorded in the audit log as an
event of its own. The intended workflow is two steps: a dry run whose output a person reads, then
the same call without the flag.

### Idempotency

- `move_emails`, `trash_emails`, `restore_emails`, `mark_emails` and `label_emails` set a state,
  so repeating a call is harmless. They need no key. Repeats should stop counting against the
  daily limit when nothing changed; today they count.
- `send_email` and `create_draft` create something new each time. They take an
  `idempotency_key` (16 to 64 characters, chosen by the client, for example an n8n execution id
  plus node name). The bridge stores the key with a hash of the arguments in the audit log. A
  repeat with the same key and arguments within 24 hours returns the first result and does
  nothing; the same key with different arguments is refused. A key whose first attempt ended in
  an unknown state (connection lost after the request left) is refused as well, with a message
  telling the owner to check the Sent folder, because a blind retry could deliver twice.

### Drafts

`create_draft(to, subject, body, cc)` would call the upstream `create_draft` (already used
internally as the first half of sending) and stop there, returning the draft's `email_id`. A
person reviews and sends it in Tuta. Open points to settle before building it: whether a draft
created this way opens and sends correctly in Tuta's own clients, which has not been tested, and
that reply drafts cannot be attached to an existing conversation with the current upstream.

### Structured audit events

One JSON object per line, versioned, written before the reply is returned:

```json
{"v": 2, "ts": "2026-12-17T08:00:00+00:00", "event_id": "01JF...", "action": "move",
 "client": "app", "transport": "http", "dry_run": false, "outcome": "ok",
 "count": 3, "ids": ["<list>/<mail>"], "to": "<folder id>", "idempotency_key_sha256": null}
```

`outcome` is `ok`, `rejected` (validation, permission or limit, with the error code) or `unknown`
(a send whose result was lost). Rejected attempts are recorded too, which today they are not.
Content rules stay as they are: ids, counts and recipient domains only.

### REST

Mutations stay MCP-only until the items above exist. If they are added to REST, they are `POST`
routes mirroring the tools, each requiring a JSON body within `TCB_MAX_BODY_BYTES`, the
`Idempotency-Key` header where the tool needs a key, and `?dry_run=true` support.

### Order of work

1. Dry run and v2 audit events for the `organize` group.
2. Named keys with per-key groups.
3. `create_draft`, after checking the result in Tuta's clients.
4. Idempotency keys for `create_draft` and `send_email`.
5. Only then consider enabling any group on the network service, starting with `drafts`.

Scheduled or model-initiated changes to the mailbox are out of scope until a person approves
each change; steps 1 to 4 are what makes such an approval step possible.
