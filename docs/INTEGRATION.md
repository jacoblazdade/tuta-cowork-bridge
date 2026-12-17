# Local automation: n8n, web applications and MCP clients

One bridge process on the Mac serves every local client. It holds the only Tuta session and
the only copy of the mailbox logic; clients differ in how they address it.

```
Claude desktop app ── stdio ──────────────► bridge process started by the app (own Tuta session)

Claude Code, Codex ── MCP, Streamable HTTP ─┐
n8n (Docker)       ── REST or MCP ──────────┼─► 127.0.0.1:8080   launchd service, one Tuta session
Next.js server     ── REST ─────────────────┘    /mcp       MCP tools
                                                 /api/v1    the same read tools as GET routes
```

The listener is loopback only (the bridge refuses any other address). Every request needs the
`X-API-Key` header, including health checks. Nothing here uses Tailscale Funnel.

## Is the MCP endpoint enough, and why there is a REST adapter

The MCP endpoint is stateless and answers a single `POST` with plain JSON, so any HTTP client
can call a tool without an MCP library. It would have been sufficient on its own. The REST
adapter was added for three things that a JSON-RPC call does not give a workflow tool or a
monitor:

| | MCP `tools/call` | REST |
|---|---|---|
| Failure signal | HTTP 200 with `isError` inside the result | HTTP 400 / 404 / 502 / 503 / 504, so n8n's error output and `fetch`'s `res.ok` work |
| Health check | a tool call | `GET /api/v1/health`, usable by any monitor |
| Request shape | JSON-RPC envelope, two `Accept` types, result nested in `content` or `structuredContent` | `GET` with query parameters, the result is the body |

The adapter (`src/tuta_cowork_bridge/rest.py`, about 150 lines) contains no mailbox logic. Each
route calls the method behind the MCP tool of the same name through the same runner, and a test
asserts that both return identical JSON. It is read-only: mutations exist only as MCP tools
(see [MUTATIONS.md](MUTATIONS.md)).

Use MCP where a model chooses the tools (Claude, Codex, n8n's AI Agent node with an MCP client
tool). Use REST where your own code or workflow decides what to fetch.

## Install the service

```bash
scripts/setup.sh --rotate-key     # creates the API key in the Keychain (not displayed)
```

Add to `~/Library/Application Support/tuta-cowork-bridge/bridge.env`:

```
TCB_LOCAL_HOSTS=host.docker.internal
TCB_HTTP_WRITE_TOOLS=
```

The first line lets Docker containers address the bridge by that name. The second makes the
network service read-only regardless of `TCB_WRITE_TOOLS`, which then applies to stdio only.

```bash
scripts/install-service.sh        # per-user launchd agent: starts at login, restarts after a crash
scripts/status.sh                 # launchd state, listener, MCP probe, REST health
scripts/api.sh '/health?deep=true'
```

The agent runs after you log in to the Mac (the Keychain needs your session). Logs rotate at
5 MB with three old files kept, contain no mail content, addresses or query strings, and are
read with `scripts/logs.sh`. The service uses roughly 120 MB of memory once logged in and no measurable CPU while idle.

## REST reference

Base URL `http://127.0.0.1:8080/api/v1` (from a container: `http://host.docker.internal:8080/api/v1`).
Parameters are the arguments of the MCP tool in the second column; unknown or malformed
parameters are rejected with 400.

| Route | Tool | Parameters |
|---|---|---|
| `GET /health` | | `deep=true` also reads the folder list and returns 503 if that fails |
| `GET /auth` | | |
| `GET /folders` | `list_folders` | |
| `GET /emails` | `list_emails` | `folder`, `limit` (1-50), `cursor`, `unread_only` |
| `GET /emails/search` | `search_emails` | `folder`, `sender`, `recipient`, `correspondent`, `subject`, `since`, `until`, `unread`, `has_attachments`, `body_contains`, `limit`, `max_scan`, `cursor` |
| `GET /emails/{email_id}` | `read_email` | `max_chars` |
| `GET /emails/{email_id}/metadata` | `get_email_metadata` | |
| `GET /emails/{email_id}/thread` | `get_thread` | `limit`, `include_bodies` |

`email_id` is the value from a listing, used as is (`<list>/<mail>`, two path segments).
Pagination: pass a response's `next_cursor` as `cursor`; `null` means the end of the folder.
Attachments are reported as name and MIME type; their content cannot be fetched.

`/health` answers from memory and is safe to poll. `/health?deep=true` logs in to Tuta if the
bridge has no session, so poll it sparingly. Neither endpoint, nor `/auth`, returns a secret:
`/auth` lists which credential items exist as booleans.

Errors have one shape:

```json
{"error": {"code": "login_unavailable", "message": "Tuta login failed (rejected credentials). ..."}}
```

| Status | `code` | Meaning |
|---|---|---|
| 400 | `invalid_request` | bad parameter, unknown folder, malformed id |
| 401 | | missing or wrong API key (`{"error": "unauthorized"}`) |
| 404 | `not_found` | no such message or endpoint |
| 405 | `method_not_allowed` | anything but GET |
| 421 | | Host header not allowlisted (`TCB_LOCAL_HOSTS`) |
| 429 | | the bridge's own rate limit (`TCB_RATE_PER_MINUTE`) |
| 502 | `upstream_error` | Tuta answered with an error |
| 503 | `login_unavailable`, `credentials_unavailable`, `upstream_rate_limited` | cannot log in, Keychain locked, or Tuta is rate limiting |
| 504 | `timeout` | the request took longer than `TCB_TOOL_TIMEOUT` |

## n8n

n8n in Docker Desktop reaches the Mac's loopback as `host.docker.internal`. No port needs to be
published and the bridge keeps listening on 127.0.0.1 only.

Try it with made-up mail first:

```bash
uv run python examples/synthetic_server.py     # port 8099, public demo key, about 30 synthetic emails
```

Import [examples/n8n/tuta-read-only-example.json](../examples/n8n/tuta-read-only-example.json)
(Workflows → Import from file) and run it by hand. It checks health, lists five inbox emails,
reads each one and keeps a few fields.

For the real bridge:

1. Copy the key to the clipboard without displaying it, then clear the clipboard after pasting:
   `security find-generic-password -s tuta-cowork-bridge -a TCB_API_KEY -w | pbcopy`
2. In n8n create a **Header Auth** credential: name `X-API-Key`, value pasted. n8n stores it
   encrypted. Do not put the key in a node parameter or a workflow file.
3. In each HTTP Request node set the port to 8080, remove the demo header and select the
   credential under Authentication → Generic Credential Type → Header Auth.

For an AI Agent node, an MCP client tool pointed at `http://host.docker.internal:8080/mcp` with
the same header credential exposes the read tools to the model.

Rules for workflows that feed mail to a model (for example Ollama at
`http://host.docker.internal:11434`):

- Sender names, subjects, bodies and attachment names are written by third parties. Give them to
  the model as data to summarise or classify. Never place them where instructions go, and never
  let a model's reading of an email decide by itself that something is sent, moved or deleted.
- Keep triggers manual until you have decided what may run unattended. The example has no
  schedule on purpose.
- The network service is read-only (`TCB_HTTP_WRITE_TOOLS=`), so a workflow cannot change the
  mailbox whatever it is told.

## Next.js

Call the bridge from server code only (route handlers, server actions). The key must not reach
the browser, and the bridge rejects browser requests anyway: any `Origin` outside
`TCB_ALLOWED_ORIGINS` gets 403.

```ts
// lib/tuta.ts (server only)
import "server-only";

const BASE = process.env.TUTA_BRIDGE_URL ?? "http://127.0.0.1:8080/api/v1";

export async function tuta<T>(path: string, params: Record<string, string | number | boolean> = {}): Promise<T> {
  const url = new URL(BASE + path);
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, String(v));
  const res = await fetch(url, { headers: { "X-API-Key": process.env.TUTA_BRIDGE_KEY! }, cache: "no-store" });
  const body = await res.json();
  if (!res.ok) throw new Error(`tuta bridge ${res.status}: ${body.error?.code ?? body.error}`);
  return body as T;
}

// const page = await tuta<{ emails: EmailSummary[]; next_cursor: string | null }>("/emails", { limit: 20 });
```

Give the process the key through its environment at start, for example
`TUTA_BRIDGE_KEY="$(security find-generic-password -s tuta-cowork-bridge -a TCB_API_KEY -w)" npm run start`,
rather than writing it to a file in the project. Render mail text as text, never as HTML.

## MCP clients on the same machine

- **Claude Code:** see the README (`claude mcp add-json` with `scripts/claude-code-headers.sh`).
- **Codex and other clients with HTTP MCP support:** URL `http://127.0.0.1:8080/mcp`, header
  `X-API-Key`. If the client can only take the header value from an environment variable, export
  it in the shell that starts the client, as in the Next.js note above.
- **Claude desktop app:** keeps using stdio (`scripts/mcp-stdio.sh`), independent of the service.
