# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Report it through GitHub's private vulnerability reporting: on this repository, open the
**Security** tab and choose **Report a vulnerability**. Only the maintainers see the report.

It helps to include:

- the version (`SERVER_VERSION` in `mattermost_mcp.py`, or `GET /health` in HTTP mode) and the
  mode you run (stdio or HTTP);
- what an attacker needs (a valid Mattermost account? network access to the endpoint?) and what
  they gain;
- the steps or the request that shows it. Never include real tokens or real messages.

## What is in scope

This server acts with the Mattermost token of whoever is using it and holds no privileges of its
own. Things worth reporting:

- reaching Mattermost data or actions the token's owner could not reach in Mattermost itself;
- one user's request being served with another user's token or identity (HTTP mode);
- a token or the text of a message ending up in a log, on disk or in an answer to someone else;
- getting around the rate limits, the request size limit or the read-only mode;
- making the server call a host other than the configured Mattermost.

Not in scope: what a user can do with their own Mattermost permissions (that is the point of the
tool), and deployments that expose the HTTP mode without the TLS-terminating reverse proxy the
README asks for.

## Supported versions

The latest release.
