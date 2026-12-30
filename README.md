# mattermost-mcp

**English** · [Español](README.es.md)

An [MCP](https://modelcontextprotocol.io) server for Mattermost. Your AI agent (Claude, Codex,
Grok…) reads and sends Mattermost messages **as you**: with your account, your permissions and
your name on every message, the way the Slack connector works for Slack.

- One Python file, `mattermost_mcp.py`. Standard library only, Python ≥ 3.9. Nothing to install.
- **stdio mode** for one person: runs on your machine with your personal access token.
- **HTTP mode** for a whole team: one public endpoint, every request carries the caller's own
  Mattermost token (OAuth or personal). The server stores no credentials.
- English by default, Spanish with `MCP_LANG=es`.

Why not a bot account? A bot posts as a bot and sees what the bot was invited to. Here the agent
sees exactly what you see and writes exactly where you can write, and Mattermost enforces it,
because every call is made with your own token.

## Tools

| Tool | What it does |
|---|---|
| `whoami` | Which user the connector acts as, and their teams |
| `list_channels` | Your channels (public, private, direct messages, groups) |
| `search_users` | Finds people, to learn their @username |
| `read_messages` | Latest messages of a channel or direct conversation |
| `read_thread` | A whole thread, from the id of any of its messages |
| `search_messages` | Search with Mattermost syntax (`from:`, `in:`, `after:`, `"phrase"`) |
| `send_message` | Sends to a channel, a `@username` (DM) or `@alice,@bob` (group); thread replies and attachments |
| `edit_message` | Edits one of your own messages |
| `add_reaction` | Reacts with an emoji |
| `find_people` | *Optional.* Looks people up in your company directory. Only present when `MATTERMOST_PEOPLE_PATH` is set: see [Optional company directory](#optional-company-directory) |

Wherever a tool takes a `channel`, these forms work: `@username` (direct message), `@alice,@bob`
(group message), `channel-name` or `~channel-name`, `team/channel-name`, the channel's display
name, or its id.

## Quick start (stdio, one user)

1. Download `mattermost_mcp.py`. That is the whole installation.
2. Create a personal access token: in Mattermost, your avatar → **Profile → Security → Personal
   Access Tokens → Create Token**. Copy the *Access Token*; it is shown only once. If that section
   is not there, personal access tokens are not enabled for your account: ask your Mattermost
   administrator. Everything the agent does goes out as you; if the token leaks, revoke it in the
   same place.
3. Register the server in your client.

### Claude Code

```bash
claude mcp add mattermost --scope user \
  -e MATTERMOST_URL=https://chat.example.com \
  -e MATTERMOST_TOKEN=YOUR_TOKEN \
  -- python3 /path/to/mattermost_mcp.py
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.mattermost]
command = "python3"
args = ["/path/to/mattermost_mcp.py"]
env = { MATTERMOST_URL = "https://chat.example.com", MATTERMOST_TOKEN = "YOUR_TOKEN" }
```

### Claude Desktop, Cursor and other stdio clients (`mcpServers` in JSON)

```json
{
  "mcpServers": {
    "mattermost": {
      "command": "python3",
      "args": ["/path/to/mattermost_mcp.py"],
      "env": { "MATTERMOST_URL": "https://chat.example.com", "MATTERMOST_TOKEN": "YOUR_TOKEN" }
    }
  }
}
```

In stdio mode `send_message` attaches files by local path (`"files": ["/path/to/report.pdf"]`).

## Multi-user HTTP mode

One endpoint for everybody, **with no stored credentials**: each request carries the token of the
person making it, and the server forwards that token to Mattermost.

```bash
MATTERMOST_URL=https://chat.example.com \
MCP_PUBLIC_URL=https://chat.example.com/mcp \
python3 mattermost_mcp.py --http --host 127.0.0.1 --port 8787
```

`MCP_PUBLIC_URL` is the URL users will type, path included (`/mcp` here). The server speaks plain
HTTP: put a TLS-terminating reverse proxy in front of it (see [Security model](#security-model)).
The proxy has to send two things to this server:

- the endpoint itself (`/mcp`), and
- `/.well-known/oauth-protected-resource` and everything under it.

The endpoint can share the host with Mattermost, as above, or live on a host of its own
(`MCP_PUBLIC_URL=https://mcp.example.com/mcp`).

### How people sign in

**Clients with OAuth (Claude, ChatGPT, Claude Code, Codex…).** A request without a token gets a
`401` whose `WWW-Authenticate` header points to the protected-resource metadata
([RFC 9728](https://www.rfc-editor.org/rfc/rfc9728)) served by this server. That metadata names
**Mattermost itself (`MATTERMOST_URL`) as the authorization server**. The client then runs the
OAuth flow against Mattermost, the user sees the normal Mattermost login, and the token Mattermost
issues is what the client sends from then on. This server takes no part in the flow and never sees
a password.

For this, Mattermost has to accept the client as an OAuth application. Either:

- *Dynamic Client Registration* is enabled in Mattermost, so clients register themselves, or
- you create an OAuth 2.0 application by hand in Mattermost (Integrations → OAuth 2.0
  Applications) and enter its client id and secret in the client.

Where these settings are, and whether Dynamic Client Registration exists at all, depends on your
Mattermost version: check the Mattermost documentation for the version you run.

In Claude Code:

```bash
claude mcp add --transport http mattermost https://chat.example.com/mcp
# with an OAuth application created by hand:
claude mcp add --transport http mattermost https://chat.example.com/mcp --client-id YOUR_CLIENT_ID --client-secret
```

**Clients with a fixed header (Grok and others).** Send a personal access token:
`Authorization: Bearer <personal access token>`.

```bash
claude mcp add --transport http mattermost https://chat.example.com/mcp \
  --header "Authorization: Bearer YOUR_TOKEN"
```

Opening the endpoint URL in a browser shows a short page with these same instructions.

### What is different from stdio

- Attachments travel inside the request as `{"filename": "...", "content_base64": "..."}`. Local
  paths are refused: the server never reads its own disk on behalf of a user.
- The transport is MCP Streamable HTTP, `POST` only. There is no server-to-client stream: `GET`
  on the endpoint answers `405` (or the help page, for browsers). A `Mcp-Session-Id` is issued on
  `initialize` and is not required afterwards; the server keeps no session state.
- `GET /health` (also `<endpoint>/health`) answers `{"status": "ok", "version": "..."}` without
  authentication.

## Docker

The image runs the HTTP mode on port 8787 as a non-root user, with a health check.

```bash
docker build -t mattermost-mcp .
docker run -d --name mattermost-mcp -p 127.0.0.1:8787:8787 \
  -e MATTERMOST_URL=https://chat.example.com \
  -e MCP_PUBLIC_URL=https://chat.example.com/mcp \
  mattermost-mcp
```

[`compose.example.yaml`](compose.example.yaml) is a hardened starting point: read-only root
filesystem, all capabilities dropped, `no-new-privileges`, memory and process limits, and an
optional Traefik example that serves `/mcp` and `/.well-known/oauth-protected-resource*` on the
Mattermost host. Copy it to `compose.yaml` and adapt it.

If the server runs next to Mattermost, set `MATTERMOST_API_URL` to the internal address (for
example `http://mattermost:8065`) so API calls do not leave the Docker network. `MATTERMOST_URL`
stays the public address: it is what users see in links and where OAuth sends them.

## Configuration

| Variable | Mode | Meaning |
|---|---|---|
| `MATTERMOST_URL` | both, **required** | Public URL of Mattermost, e.g. `https://chat.example.com`. Used for links and, in HTTP mode, announced as the OAuth authorization server |
| `MATTERMOST_TOKEN` | stdio, **required** | Your personal access token. Not used in HTTP mode |
| `MATTERMOST_API_URL` | both | Internal URL for API calls, e.g. `http://mattermost:8065`. Default: `MATTERMOST_URL` |
| `MATTERMOST_TEAM` | both | Default team. Only needed if you belong to several |
| `MATTERMOST_SIGNATURE` | both | Text appended to every message sent, e.g. `_(via agent)_` |
| `MATTERMOST_READ_ONLY` | both | `1`, `true` or `yes`: removes `send_message`, `edit_message` and `add_reaction` |
| `MATTERMOST_PEOPLE_PATH` | both | Path of a directory endpoint on the Mattermost server, e.g. `/plugins/com.example.directory/api/v1/people`. Enables `find_people`. Must start with `/` |
| `MCP_LANG` | both | `en` (default) or `es`: language of tool descriptions, results, errors, the help page and the log. Any other value means `en` |
| `MCP_PUBLIC_URL` | HTTP, **required** | Public URL of the endpoint, path included, e.g. `https://chat.example.com/mcp` |
| `MCP_RATE_LIMIT` | HTTP | Calls per minute per user; each message of a batch counts. Default `60` |
| `MCP_HOST` | HTTP | Default for `--host`. Default `127.0.0.1` |
| `MCP_PORT` | HTTP | Default for `--port`. Default `8787` |

Command line: `--http` selects the HTTP mode; `--host` and `--port` say where it listens.
`python3 mattermost_mcp.py --help` prints this summary.

## Security model

- **It acts with the user's own permissions.** Every call to Mattermost is made with the token of
  the person using the agent. The server has no account and no privileges of its own: it cannot
  read or write anything that person could not read or write in Mattermost.
- **Tokens are forwarded, never stored or logged.** In stdio mode the token lives in the
  environment of the process. In HTTP mode it arrives with each request, goes to Mattermost and is
  dropped. The only thing kept, in memory and for 60 seconds, is a SHA-256 hash of each token
  Mattermost has just accepted, next to the profile of its user, so that not every message costs an
  extra round trip. After those 60 seconds the entry is no longer used, and it is deleted the next
  time that token is seen or anyone else signs in. Nothing is written to disk.
- **In HTTP mode, run it behind a TLS-terminating reverse proxy and do not expose it directly.**
  The server speaks plain HTTP, so without the proxy tokens would cross the network in clear text.
  It also takes the client IP from the **last** entry of `X-Forwarded-For`, which is the one your
  proxy appends. Reached directly, a client could put anything there and dodge the per-IP limit.
  With more than one proxy in the chain, check that the last entry is still the real client: if
  every request arrives with the same address, all users share that limit. By default the server
  listens on `127.0.0.1` only.
- **Limits.** In HTTP mode: 60 calls per minute per user by default (`MCP_RATE_LIMIT`; each
  message of a batch counts as one call) and 30
  failed tokens per minute per client IP, both answered with `429`; 30 MB per request, answered
  with `413`. In both modes: 20 MB per attachment (a larger one is refused) and 10 attachments per
  message (any beyond the tenth are ignored). The per-IP limit counts token checks against
  Mattermost: a token accepted in the last 60 seconds is not checked again and does not count.
- **What is logged** (to stderr): the startup line, with the address the server listens on and
  the two public URLs; who started a session, from which IP and with which client; rejected tokens
  (the IP, never the token); who sent a message to which channel or user, and the post id; who
  edited which post; and unexpected errors, as Python names them. **Never the text of a message**,
  never a token.
- **What the agent can be told to do.** Messages it reads are untrusted text written by other
  people, and it can write in your name. The server tells the agent to confirm with you before
  writing to others unless you asked for it; keep your client's tool confirmations on, or set
  `MATTERMOST_READ_ONLY=1` for an agent that only reads.
- **Ids and names coming from the agent** are validated or percent-encoded before they go into a
  Mattermost URL, and a name that is `.` or `..` is never sent, so a crafted channel or post
  reference cannot reach another API path.

To report a vulnerability see [SECURITY.md](SECURITY.md).

## Optional company directory

`find_people` answers "who is the accountant?", "who knows about X?", "who is out today?". The
data is not in Mattermost, so the tool only exists if you point it at an endpoint that has it:
set `MATTERMOST_PEOPLE_PATH` to a path **on your Mattermost server**, typically served by a plugin
of yours. Without the variable the tool is neither listed nor callable.

Any service that honours this contract works.

**Request**

```
GET {MATTERMOST_API_URL or MATTERMOST_URL}{MATTERMOST_PEOPLE_PATH}?limit=15&q=garcia
Authorization: Bearer <the user's own Mattermost token>
X-Requested-With: XMLHttpRequest
```

| Parameter | Sent when the agent passes | Meaning |
|---|---|---|
| `limit` | always (default 15, between 1 and 50) | Maximum number of people to return |
| `skill` | `skill` | People who know about this topic |
| `department` | `department` | Members of this department |
| `absent=1` | `absent_today: true` | People who are absent today |
| `q` | `query` | Free text: name, job title, department or extension |

Exactly one of `skill`, `department`, `absent` or `q` is sent, in that order of preference.
Authenticating the token and deciding what this user may see is up to your endpoint. The server
waits up to 20 seconds for the answer.

**Response**: `200` with JSON.

```json
{
  "total": 1,
  "people": [
    {
      "name": "Alice Example",
      "mm_username": "alice",
      "job_title": "Engineer",
      "department": "Engineering",
      "manager": "Carol Example",
      "manager_username": "carol",
      "work_phone": "101",
      "mobile": "555-0100",
      "email": "(work e-mail address)",
      "location": "Head office",
      "absent": true,
      "absent_until": "2026-01-15",
      "skills": ["python", "mattermost"]
    }
  ]
}
```

| Field | Type | Notes |
|---|---|---|
| `people` | array | The matches. Empty or missing means "no results" |
| `total` | number | Total number of matches, which may be more than those returned. Default: the length of `people` |
| `name` | string | Shown first on each line |
| `mm_username` | string | Mattermost username, shown as `@username` so the agent can write to the person |
| `job_title`, `department`, `location` | string | |
| `manager`, `manager_username` | string | Name of the manager and, optionally, their Mattermost username |
| `work_phone`, `mobile`, `email` | string | |
| `absent` | boolean | Absent today |
| `absent_until` | string | Shown as given. Takes precedence over `absent` |
| `skills` | array of strings | |

Every field of a person other than `name` is optional; missing ones are left out of the line.

**Errors**: `401` is treated as an expired Mattermost session; `404` as "the directory is not
available"; any other error status is reported to the agent with its code.

## Development and tests

```bash
python3 -m unittest discover -s tests -v
```

No dependencies and no network: the tests start a fake Mattermost API on `127.0.0.1` and run the
server against it, in both modes and both languages. `tests/golden/` holds recordings of the last
Spanish-only version; the Spanish output is compared against them byte for byte. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE).
