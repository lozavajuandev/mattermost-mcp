# Golden recordings of v0.3.0

v0.3.0 was the last version that only spoke Spanish, and it is what existing Spanish deployments
run. These files record what it answered, what it logged and what it sent to Mattermost for a long
list of requests, against the fake Mattermost of `tests/support.py`:

| File | Content |
|---|---|
| `v030_static.json` | `tool_defs()` for both attachment styles, the `instructions` text, the landing page |
| `v030_stdio.json` | stdio sessions: each input line with the output line, the log lines and the Mattermost requests it caused |
| `v030_http.json` | HTTP sessions: each request with the status, headers, body, log lines and Mattermost requests |
| `attachment.txt` | A file some of the recorded requests attach |

`tests/test_i18n.py` replays the same requests against the current code with `MCP_LANG=es` and
compares everything byte for byte. Three things differ from v0.3.0 by design and are masked with
`<<...>>` markers in the recordings: the server version, the description of `find_people`, and the
`Content-Length` of the two HTTP answers that carry that description. A fourth is in the requests
rather than in the answers: v0.3.0 called a fixed directory path, so the recordings say
`<<people-path>>` where it was and every session sets `MATTERMOST_PEOPLE_PATH`, which v0.3.0 did
not have.

A few answers of v0.3.0 were bugs that needed a malformed request or an unusual configuration to
show (an empty batch, params that are not an object, a public URL without a path). The current
code answers those differently on purpose. The recordings still say what v0.3.0 did:
`fixed_since_v030()` in `tests/test_i18n.py` rewrites the expectation of each one by hand, with
the reason, and a test keeps the list of rewrites closed.

These files were generated once and cannot be regenerated: v0.3.0 is not part of this repository.
Do not edit them to make a test pass. If a Spanish string or a request to Mattermost has to change,
that is a visible change for existing users: say so in the pull request and in the changelog, and
change the affected expectation by hand in `fixed_since_v030()`.
