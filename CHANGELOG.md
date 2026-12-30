# Changelog

## 0.4.0 (2026-12-30)

First public release. Earlier versions were internal and Spanish only.

### Added

- **Two languages.** New `MCP_LANG`: `en` (default) or `es`. Tool and schema descriptions, the
  `instructions` text, tool results, error messages, HTTP error bodies, the landing page, exit
  messages and log lines exist in both. Any other value means `en`.
- **`MATTERMOST_PEOPLE_PATH`.** `find_people` is now optional and generic: it queries the
  directory endpoint at that path on the Mattermost server. Without the variable the tool is
  neither listed nor callable. The request and response contract is documented in the README.
- A test suite (standard library `unittest`, fake Mattermost API, no network), English and
  Spanish READMEs, `compose.example.yaml`, `SECURITY.md`, `CONTRIBUTING.md`, CI workflow.

### Changed

- **The default language is English.** Deployments that ran 0.3.0 keep their Spanish texts by
  setting `MCP_LANG=es`: with it, everything the server says and sends is identical to 0.3.0,
  with the exceptions listed below. This is checked byte for byte by the tests.
- **`find_people` needs `MATTERMOST_PEOPLE_PATH`.** It used to call a fixed plugin path.
  Deployments that used it must now set the variable to that path.
- The description of `find_people` and its "not available" error describe a generic company
  directory instead of a specific product.
- `post_id` (`read_thread`, `edit_message`) and `reply_to` (`send_message`) must be Mattermost ids
  (26 lowercase letters or digits). Anything else is refused with a clear error before any call
  to Mattermost. Usernames and channel names are percent-encoded as a single URL path segment.
- `MATTERMOST_PEOPLE_PATH` must start with `/`; otherwise the server refuses to start.
- Python 3.9 is the minimum supported version.

### Fixed

Bugs of 0.3.0 that needed a malformed request, an unusual configuration or a failing Mattermost
to show. With `MCP_LANG=es`, these and the items under "Changed" are the only differences from
0.3.0.

- **`MCP_PUBLIC_URL` without a path** (`https://mcp.example.com`): the endpoint was served at
  `/mcp`, but the landing page, the startup log and the OAuth protected-resource metadata
  announced the bare URL, where every request got a 404. They now announce the URL that is served.
- Params that are not an object (`"params": [1]`) are answered with `-32602 Invalid params`
  instead of `-32603 Internal error` and a traceback line in the log.
- An empty batch (`[]`) is answered with `-32600 Invalid request`, as JSON-RPC 2.0 asks, instead
  of silence (stdio) or `202` (HTTP).
- HTTP mode: `initialize` with a `clientInfo` that is not an object is answered like any other,
  instead of closing the connection without an answer.
- HTTP mode: the client name written to the log on `initialize` stays on one line, without control
  characters, and is cut at 60 characters. A signed-in client could use it to write log lines of
  its own.
- HTTP mode: each message of a batch counts against `MCP_RATE_LIMIT`. A batch used to count as
  one call, so one request could carry any number of calls to Mattermost.
- JSON nested too deep to read is answered with `-32700 Invalid JSON`. It used to close the
  connection without an answer (HTTP) or stop the server (stdio).
- A user or channel called `.` or `..` is reported as not found without asking Mattermost. Names
  are percent-encoded as one path segment, but those two keep their meaning however they are
  written.
- An answer of Mattermost that is not JSON (a web page: the URL reaches something else) and a
  connection cut half way are reported as such. They used to close the connection without an
  answer at sign-in (HTTP) and to show as an internal error in a tool. `find_people` reports a
  directory that cannot be reached the same way.
- A tool argument of the wrong type (a number where text is expected) is answered as a tool
  error the caller can read, not as an internal error.
- HTTP mode: the cached sign-in of a token is deleted once its 60 seconds are over, when it is
  looked up or when anyone else signs in. It used to stay in memory, unused, until 5,000 entries
  had piled up.
- stdio mode reads and writes UTF-8 whatever the locale says. With another encoding (a Windows
  console, `LANG=C`) the first character outside it stopped the server.

### Removed

- Every reference to a specific organisation: host names, server paths and plugin ids.
