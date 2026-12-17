# tuta-cowork-bridge

Self-hosted MCP bridge connecting **Tuta Mail** to **Claude Cowork** and other remote MCP
clients — **read-only by default**, with opt-in tools for cleaning up and sending mail.

> **Unofficial — use at your own risk.** This project is not affiliated with or endorsed by
> Tuta GmbH or Anthropic. Tuta has no public API; this bridge relies on the community
> reverse-engineered client in [tutaproxy](https://github.com/peix2/tutaproxy-public), which can
> break when Tuta changes its protocol. Using an unofficial client may conflict with Tuta's
> terms of service — see [Terms of service](#terms-of-service) before connecting your account.

Out of the box Claude can list, search and read your mail, follow threads and draft replies
**in the conversation**; nothing can be modified. If you opt in (`TCB_WRITE_TOOLS`), Claude can
also move, trash/restore, mark and label mail, create/rename folders and send mail to an
allowlist of recipients — see [Write tools](#write-tools-opt-in). Permanent deletion is never
available. Tools that are not enabled do not exist in the server, and calls to them are
rejected at the HTTP boundary.

```
Claude Cowork (Anthropic cloud)
      │ HTTPS + X-API-Key
      ▼
Tailscale Funnel (public HTTPS, TLS terminated by tailscaled)
      │ http://127.0.0.1:8080/mcp
      ▼
tuta-cowork-bridge ── API-key guard ── 7 read-only MCP tools
      │
      ▼
tutaproxy TutaClient (pinned submodule) ──► Tuta servers
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and [SECURITY.md](SECURITY.md) for the
threat model.

## Tools

| Tool | What it does |
|---|---|
| `list_folders` | Folders and labels (id, name, type) |
| `list_emails` | Newest emails in a folder, metadata only; `unread_only`, cursor paging |
| `search_emails` | Bounded newest-first scan of one folder: sender, recipient, correspondent, subject, date range, unread, attachments, optional body text (≤ 25 bodies per call) |
| `read_email` | Headers, full recipient lists, attachment names, plain-text body (≤ 50 000 chars) |
| `get_email_metadata` | Same without the body |
| `get_thread` | The conversation an email belongs to, optionally with bodies |
| `connector_status` | Version, read-only flag, enabled write groups, Tuta session state |

Reading an email does **not** mark it as read. Custom folders and labels work everywhere a
folder is accepted, by name or `folder_id` (e.g. `search_emails(folder="Example folder", sender="…")`).

### Write tools (opt-in)

Enable groups with `TCB_WRITE_TOOLS` in your private `bridge.env`, then `scripts/install-service.sh`:

| Group | Tools | Notes |
|---|---|---|
| `organize` | `move_emails`, `trash_emails`, `restore_emails`, `mark_emails` | "Delete" = Trash. `restore_emails` returns mail to the folder it was trashed from. Move targets: inbox, archive, spam, custom folders. |
| `folders` | `create_folder`, `rename_folder`, `label_emails` | Custom folders only; no folder deletion. Labels must already exist. |
| `send` | `send_email` | Plain-text mail from your address. Every recipient must match `TCB_SEND_ALLOWLIST` (default `me` = only yourself; also `name@domain`, `@domain`, or `*`). No BCC, no attachments, max 10 recipients. Sent as a new message (not threaded). |

Server-side guardrails regardless of the client: ≤ 50 emails per call, daily caps
(`TCB_DAILY_WRITE_LIMIT` modified emails, `TCB_DAILY_SEND_LIMIT` sends), no automatic retry for
sends, and a private audit log (`TCB_AUDIT_FILE`, JSON lines, ids/actions/recipient domains only —
never subjects, bodies or addresses) that also powers undo and the caps. Write tools carry
`readOnlyHint=false` (and `destructiveHint=true` for trash/send) so clients can ask before running
them. **Inbox rules are not supported** (Tuta's rule storage is not implemented by the client
library); create rules in the Tuta app — Claude can propose them and sort existing mail with
`move_emails`.

## Requirements

- macOS (Apple Silicon or Intel) with a user that stays logged in, or Linux / a container (see
  [Other deployments](#other-deployments))
- [uv](https://docs.astral.sh/uv/), git, Python 3.12–3.13 (uv installs it if needed)
- [Tailscale](https://tailscale.com) with HTTPS certificates and Funnel enabled for the
  machine (for Claude Cowork / claude.ai), or any other TLS reverse proxy you trust
- A Tuta account. With 2FA, add a **separate Authenticator (TOTP) factor** for the bridge
  (passkeys/security keys cannot be used unattended)

## Install (macOS + Tailscale Funnel)

```bash
git clone --recurse-submodules https://github.com/jacoblazdade/tuta-cowork-bridge.git
cd tuta-cowork-bridge
scripts/setup.sh            # deps, settings, credentials into the Keychain, API key
scripts/live-check.sh       # one Tuta login, prints counts only
scripts/install-service.sh  # launchd agent, loopback listener on 127.0.0.1:8080
```

`setup.sh` asks for your Tuta email, password and (optionally) a TOTP seed at `security`'s
hidden prompt; values go straight into your login Keychain (service `tuta-cowork-bridge`). If
you add a new TOTP factor in Tuta, confirm it with the code from `scripts/totp-code.sh`.

Publish through Funnel. If another service already uses `/` on port 443, mount the bridge
under a prefix — Tailscale strips it before proxying:

```bash
scripts/funnel.sh on --path /tuta     # → https://<machine>.<tailnet>.ts.net/tuta/mcp
scripts/external-check.sh https://<machine>.<tailnet>.ts.net/tuta/mcp
```

`funnel.sh off --path /tuta` removes only the bridge's route. Do **not** use
`tailscale funnel --https=443 off`: it removes every route on that port.

### Retrieve the API key

Copy it to the clipboard without displaying it, paste it where needed, then clear the
clipboard:

```bash
security find-generic-password -s tuta-cowork-bridge -a TCB_API_KEY -w | pbcopy
pbcopy < /dev/null
```

### Connect Claude Cowork / claude.ai

1. Claude → **Customize → Connectors → + Add → Add custom connector**
   (Team/Enterprise: an owner adds it under *Organization settings → Connectors*).
2. Name: `Tuta Mail (Self-Hosted)`; URL: `https://<machine>.<tailnet>.ts.net/tuta/mcp`.
3. Authentication: no OAuth / no sign-in. Add a **request header** `X-API-Key` with the key.
4. Enable the connector in a Cowork session (connector/tools menu) and ask e.g.
   *"Show me my latest 10 emails."*

Connections come from Anthropic's cloud, so the URL must be publicly reachable — a
tailnet-only `tailscale serve` URL is not enough.

### Connect Claude Code (same machine)

Uses the running service over loopback; the key is fetched from the Keychain at connect
time by a `headersHelper`, so it is never written to Claude Code's config:

```bash
claude mcp add-json --scope user tuta-mail \
  "{\"type\":\"http\",\"url\":\"http://127.0.0.1:8080/mcp\",\"headersHelper\":\"$PWD/scripts/claude-code-headers.sh\"}"
claude mcp get tuta-mail
```

For a client without header support, `tuta-cowork-bridge stdio` serves the same tools over
stdio (it logs in to Tuta separately).

### Connect the Claude desktop app (same machine, no port)

The app starts the bridge itself over stdio. Point an entry under `mcpServers` in
`~/Library/Application Support/Claude/claude_desktop_config.json` at the launcher, using its
absolute path:

```json
{"command": "/absolute/path/to/scripts/mcp-stdio.sh"}
```

`scripts/mcp-stdio.sh` loads `bridge.env`, so the write groups, send allowlist, daily limits and
audit log are the same as the service's. It needs no API key and opens no port. The launchd
service is not needed for this path. The HTTP guard does not run here: no API key, Origin or
request-body checks and no per-minute rate limit, because the only client is the process that
started the bridge. Quit and reopen the app to restart the bridge.

How this path behaves:

- **Nothing shows up in `launchctl list`, and `scripts/status.sh` reports "not loaded".** The app
  owns the process. Check it with the `connector_status` tool, `pgrep -fl 'tuta-cowork-bridge stdio'`
  and `scripts/logs.sh`.
- **One Tuta login per bridge process, made on the first mailbox call**, with the credentials from
  the Keychain. The app may start more than one bridge (for example one per window type); each
  logs in on its own. The session lives in memory only and is logged out when the app closes the
  bridge or stops it with a signal.
- **After changing your Tuta password** (Tuta closes the other sessions): run
  `scripts/setup.sh --credentials`. A running bridge notices the new Keychain values on the next
  call and logs in again; no restart is needed. Until then tool calls answer with
  "Tuta login failed (rejected credentials)" and the bridge makes no further login attempts.

### Connect n8n, a web application or other local software

The service also answers plain `GET` requests under `/api/v1` (folders, listing, search, read,
health), read-only and behind the same API key. [docs/INTEGRATION.md](docs/INTEGRATION.md) has
the endpoint reference, the n8n and Next.js setup, and a synthetic-mailbox server for trying an
integration without a Tuta account. [docs/MUTATIONS.md](docs/MUTATIONS.md) describes the write
tools and what is planned for them.

## Operating

| Task | Command |
|---|---|
| Health (launchd, listener, authenticated probe, REST health, Funnel routes) | `scripts/status.sh` |
| REST health / login check | `scripts/api.sh /health` · `scripts/api.sh '/health?deep=true'` |
| Start / stop / restart | `scripts/start.sh` · `scripts/stop.sh` · `scripts/restart.sh` |
| Logs (redacted, no mail content) | `scripts/logs.sh [lines]` · `scripts/logs.sh -f` |
| Public endpoint check | `scripts/external-check.sh <url>` |
| Rotate the API key | `scripts/setup.sh --rotate-key && scripts/restart.sh`, then update clients |
| Re-enter Tuta credentials | `scripts/setup.sh --credentials && scripts/restart.sh` |
| Tests (synthetic data only) | `scripts/test.sh` |
| Uninstall the service | `scripts/install-service.sh --remove` |
| Review write actions | `tail ~/Library/Application\ Support/tuta-cowork-bridge/audit.jsonl` |

To run a second instance on the same machine (e.g. a test checkout), give it its own
`TCB_LABEL`, `TCB_PORT`, `TCB_CONFIG_DIR` and `TCB_KEYCHAIN_SERVICE`.

Private state lives outside the repository: settings in
`~/Library/Application Support/tuta-cowork-bridge/bridge.env`, logs in
`~/Library/Logs/tuta-cowork-bridge/`, the agent in
`~/Library/LaunchAgents/io.github.tuta-cowork-bridge.plist`, secrets in the Keychain.

## Configuration

All settings are `TCB_*` environment variables; see [.env.example](.env.example). Highlights:
`TCB_HOST`/`TCB_PORT`/`TCB_MCP_PATH` (listener, loopback enforced), `TCB_PUBLIC_HOSTS`
(Host-header allowlist), `TCB_CREDENTIAL_BACKEND` (`keychain` or `file`),
`TCB_RATE_PER_MINUTE`, `TCB_TOOL_TIMEOUT`, `TCB_SOURCE_URL` (source link shown by
`connector_status`; keep it pointing at the code you run — AGPL §13).

## Other deployments

The application only needs a loopback (or container-internal) listener and an HTTPS proxy
that forwards the `X-API-Key` header:

- **Linux / systemd:** `TCB_CREDENTIAL_BACKEND=file` with `TCB_CREDENTIALS_FILE` pointing to a
  `chmod 600` file outside the repo (`TUTA_EMAIL`, `TUTA_PASSWORD`, `TUTA_TOTP_SECRET`,
  `TCB_API_KEY`), run `tuta-cowork-bridge serve`, front it with Tailscale Funnel, Caddy, etc.
- **Container:** mount the credentials file read-only, set `TCB_HOST=0.0.0.0` and
  `TCB_ALLOW_NON_LOOPBACK=1`, and publish the port on `127.0.0.1` only.

## What works

Checked against synthetic mail in the test suite (`scripts/test.sh`); the read tools and login are
also covered by `scripts/live-check.sh`, which prints counts only.

| Area | State |
|---|---|
| Folders and labels | `list_folders`; with the `folders` group also `create_folder`, `rename_folder`, `label_emails` (existing labels only). No folder or label deletion. |
| List and search | `list_emails`, `search_emails` (one folder per call, bounded scan). Senders and recipients with non-ASCII names or internationalized addresses are returned as they are. |
| Read | `read_email`, `get_email_metadata`, `get_thread`. Reading never marks a message as read. |
| Attachments | Names and MIME types only. No download, no upload, no sending with attachments. |
| Drafts | The Drafts folder can be listed and its messages read. Drafts cannot be created, edited or sent. |
| Move / trash | `organize` group: `move_emails` (inbox, archive, spam, custom folders), `trash_emails`, `restore_emails`, `mark_emails`. Trash is the only form of deletion. |
| Send | `send` group: `send_email`, plain text, new message only, recipients limited by `TCB_SEND_ALLOWLIST`. No reply threading, BCC or attachments. |
| Calendar, contacts, Drive | Not available. The upstream libraries have such functions; this bridge registers none of them. |

## Limitations

- **Unofficial protocol.** Tuta can reject the pinned client version (HTTP 474) or change its
  model; updating means moving the tutaproxy submodule to a newer reviewed release.
- **No server-side search.** Tuta's search index lives in its clients. `search_emails` scans one
  folder newest-first (default 300, max 2000 messages per call, continue with `next_cursor`).
  Body search fetches at most 25 bodies per call. No full-text index is built.
- `recipient` matches the **first** recipient only (full lists come from `read_email`).
- Attachments: names and types only; contents are never downloaded.
- Threads list up to 100 conversation entries.
- After a macOS reboot with FileVault, nothing runs until the user logs in (the login Keychain
  and the per-user launchd agent need the session). Tailscale's GUI app has the same
  requirement.
- `kill -9`/power loss skips the Tuta logout; that session expires server-side.
- One Tuta session per bridge process; the API key is read at startup (restart after rotation).
- Write tools: no inbox rules, no folder deletion, no permanent deletion, no drafts, no
  attachments; `send_email` does not thread replies into the original conversation.

## Terms of service

Read [Tuta's terms](https://tuta.com/terms) yourself; this is not legal advice. Points relevant
to this project (as of October 2026):

- **Reverse engineering (§ 12):** the licence excludes reverse engineering unless permitted by law
  or contract. This bridge does not reverse-engineer anything itself, but depends on tutaproxy,
  which does (Tuta's own clients are open source; EU law permits some reverse engineering for
  interoperability). Tuta may block service for terms violations (§ 11.1).
- **Sending limits (§ 7.2–7.4):** no more than 100 emails per hour, no bulk mailings, no mail to
  recipients without consent. The `send` group defaults to 20 sends/day and your own address only;
  keep any changes well within these limits.

You are responsible for how you use this software with your account.

## Acknowledgements and licence

Built on [tutaproxy](https://github.com/peix2/tutaproxy-public) (Tuta API client and crypto) and
[TutaMCP](https://github.com/peix2/tutamcp-public) (mail decryption helpers) by peix2, both
AGPL-3.0-or-later, used unmodified as pinned git submodules. Neither project's MCP tools are
registered. Generic improvements are intended to go upstream.

Licensed under **AGPL-3.0-or-later** ([LICENSE](LICENSE)), matching upstream. If you run a modified
version for others over a network, you must offer them its source (set `TCB_SOURCE_URL`). The
software comes with no warranty (LICENSE §§ 15–16).

*Tuta* and *Tutanota* are trademarks of Tuta GmbH. *Claude* and *Claude Cowork* are trademarks of
Anthropic PBC. *Tailscale* is a trademark of Tailscale Inc. Names are used only to describe
compatibility.
