# Contributing

Thanks for helping. The project is small on purpose; these rules keep it that way.

1. **Standard library only.** No third-party packages, at run time or in the tests. Python 3.9
   must keep working.
2. **One file.** The server is `mattermost_mcp.py`. People install it by copying that file.
3. **Tests are required.** Every change in behaviour comes with a test named after the rule it
   protects (`test_reply_into_another_channel_is_refused...`, not `test_send_3`). Run them with:

   ```bash
   python3 -m unittest discover -s tests -v
   ```

   They use the fake Mattermost in `tests/support.py`: no network, no real server. Extend its
   seed data by adding to it; do not change what is there, the recordings in `tests/golden/`
   depend on it.
4. **Both languages.** Every string a user or the model can read is an English literal wrapped in
   `_()` with its Spanish entry in the `ES` table (the landing page keeps both versions in
   `LANDING`). The tests fail if an entry is missing or unused. Comments, docstrings and `--help`
   are English only.
5. **Spanish does not drift.** `tests/golden/` records what the last Spanish-only version said
   and sent to Mattermost, and the tests compare the Spanish output with it byte for byte. If you
   mean to change one of those strings or requests, say so in the pull request and update the
   expectation in the same change.
6. **Nothing specific to one organisation**: no host names, plugin ids or people. Use
   `chat.example.com` in examples.

Security problems: see [SECURITY.md](SECURITY.md), not a public issue.
