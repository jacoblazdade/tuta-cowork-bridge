# Changelog

All notable changes to this project. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Security
- Dependencies raised for published advisories: aiohttp 3.13.5 to 3.14.5, cryptography 44.0.3
  to 50.0.2 (bundles a fixed OpenSSL), certifi 2026.7.22 to 2026.11.20 (removes distrusted
  roots), opentelemetry-api 1.45.1 to 1.46.1, and for development pytest 8.4.2 to 9.0.3 with
  pytest-asyncio 1.5.0. aiohttp and cryptography are now ahead of tutaproxy's own pins.
- The MCP path accepts POST only (405 otherwise). A `GET` used to open an event stream that
  never carried anything and held a connection.
- A JSON-RPC body whose object repeats a key is refused (400), so the tool allowlist check and
  the MCP layer cannot read one request two ways.

### Added
- Read-only REST adapter under `/api/v1` on the network service (folders, list, search, read,
  metadata, thread, `health`, `auth`) for n8n, web applications and monitors. It calls the same
  code as the MCP tools and returns the same JSON, with an HTTP status per outcome.
- `TCB_HTTP_WRITE_TOOLS`: write groups of the network service only, so it can be read-only while
  stdio clients keep write tools. Unset keeps the previous behaviour.
- `TCB_LOCAL_HOSTS`: extra Host names for loopback clients such as Docker's `host.docker.internal`.
- `examples/synthetic_server.py` (the service on a made-up mailbox) and an n8n example workflow.
- `docs/INTEGRATION.md`, `docs/MUTATIONS.md`, `scripts/api.sh`; `scripts/status.sh` shows REST health.
- `scripts/mcp-stdio.sh`: starts the bridge over stdio for the Claude desktop app, with the same
  `bridge.env` settings as the launchd service. No port and no API key on this path.
- README: "What works" table (attachments, drafts, calendar, move/trash/send) and how the stdio
  path behaves.

### Fixed
- Re-authentication after a Tuta password change: a login pause caused by rejected credentials
  now ends as soon as the stored credentials differ from the ones that failed, so
  `scripts/setup.sh --credentials` is enough and the bridge needs no restart. Tool errors for a
  failed login name the reason and the fix instead of "Tuta API error (HTTP 401)".
- stdio: SIGTERM/SIGINT/SIGHUP now log out of Tuta and exit. Before, a bridge stopped by a
  signal left its Tuta session open.
- stdio: the Keychain helper no longer inherits the bridge's stdin (the JSON-RPC channel).
- `bridge.env`: a last line without a trailing newline was ignored, and Windows line endings
  ended up in values (launcher and `install-service.sh`).
- The log file is created owner-only (0600); an existing one is tightened at startup.

## 1.1.0 — 2026-10-18

### Added
- Opt-in write groups via `TCB_WRITE_TOOLS` (read-only remains the default):
  - `organize`: `move_emails`, `trash_emails`, `restore_emails`, `mark_emails`
  - `folders`: `create_folder`, `rename_folder`, `label_emails`
  - `send`: `send_email`, restricted by `TCB_SEND_ALLOWLIST` (default: own address only)
- Guardrails: at most 50 emails per call, daily caps (`TCB_DAILY_WRITE_LIMIT`,
  `TCB_DAILY_SEND_LIMIT`), Trash instead of deletion with restore to the original folder,
  private JSON-lines audit log (`TCB_AUDIT_FILE`), no BCC/attachments, HTML-escaped bodies,
  no automatic retry for sends.
- Claude Code `headersHelper` script that reads the API key from the Keychain at connect time.
- `scripts/external-check.sh` for testing the public endpoint over the public ingress path.
- Terms-of-service and trademark notes; issue templates; Dependabot; CI actions pinned by SHA.

### Changed
- Licence is now AGPL-3.0-or-later, matching upstream.
- `get_email_metadata` no longer reports `sender_authentication` (Tuta returns null for it at
  the model version used).
- CI secret scan runs the gitleaks CLI over the full history.

## 1.0.0 — 2026-10-18

Initial release: read-only Tuta Mail MCP bridge.

- Seven read-only tools: `list_folders`, `list_emails`, `search_emails`, `read_email`,
  `get_email_metadata`, `get_thread`, `connector_status`.
- Streamable HTTP (stateless, JSON) on a loopback listener behind any TLS proxy (Tailscale
  Funnel documented); `X-API-Key` authentication; tool allowlist enforced in the HTTP guard and
  the MCP registry; Host/Origin checks, body limit, rate limit, timeouts.
- Bounded newest-first folder reading (MailSetEntry paging + load-multiple) instead of
  downloading whole mail bags.
- macOS Keychain or chmod-600 file credentials; TOTP 2FA via a dedicated factor; login backoff.
- launchd service, helper scripts, redacted logging, tests with encrypted synthetic mail.
- Upstream tutaproxy v1.3.18 and TutaMCP v0.1.8 as pinned submodules.
