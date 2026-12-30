# The multi-user HTTP mode of mattermost-mcp, as an unprivileged user.
# Required at run time: MATTERMOST_URL and MCP_PUBLIC_URL (see README.md).
FROM python:3.12-alpine
RUN adduser -D -H -u 10001 mcp
COPY mattermost_mcp.py /app/mattermost_mcp.py
USER mcp
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s CMD wget -qO- http://127.0.0.1:8787/health || exit 1
ENTRYPOINT ["python3", "-u", "/app/mattermost_mcp.py", "--http", "--host", "0.0.0.0", "--port", "8787"]
