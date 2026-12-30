"""The public HTTP mode: every request authenticates with the caller's own Mattermost token."""

import http.client
import json
import unittest
from unittest import mock

import support
from support import server

PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test-client", "version": "1"}}}
PRM_URL = "https://chat.example.com/.well-known/oauth-protected-resource/mcp"


def tool_call(name, **arguments):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


class Authentication(support.ServerCase):
    def assert_challenge(self, r, description):
        self.assertEqual(r.status, 401)
        self.assertEqual(r.json(), {"error": "invalid_token", "error_description": description})
        self.assertEqual(r.headers["www-authenticate"],
                         'Bearer realm="mattermost-mcp", resource_metadata="%s", scope="user", '
                         'error="invalid_token", error_description="%s"' % (PRM_URL, description))

    def test_request_without_token_gets_401_pointing_at_the_resource_metadata(self):
        srv = self.http()
        self.assert_challenge(srv.rpc(PING, token=None), "Sign in with your Mattermost account")
        self.assertEqual(self.fake.requests, [])

    def test_short_token_gets_401_without_asking_mattermost(self):
        srv = self.http()
        self.assert_challenge(srv.rpc(PING, token="short"), "Sign in with your Mattermost account")
        self.assert_challenge(srv.rpc(PING, token="x" * 12), "Sign in with your Mattermost account")
        self.assertEqual(self.fake.requests, [])

    def test_other_authorization_schemes_get_401(self):
        srv = self.http()
        r = srv.rpc(PING, token=None, headers={"Authorization": "Basic dXNlcjpwYXNzd29yZHBhc3N3b3Jk"})
        self.assert_challenge(r, "Sign in with your Mattermost account")
        self.assertEqual(self.fake.requests, [])

    def test_token_rejected_by_mattermost_gets_401(self):
        srv = self.http()
        self.assert_challenge(srv.rpc(PING, token=support.TOKEN_UNKNOWN), "Mattermost token invalid or expired")
        self.assertEqual([r["path"] for r in self.fake.requests], ["/api/v4/users/me"])

    def test_valid_token_gets_200(self):
        r = self.http().rpc(PING)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json(), {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(r.headers["content-type"], "application/json")

    def test_deactivated_user_gets_401(self):
        self.assert_challenge(self.http().rpc(PING, token=support.TOKEN_DAVE), "User deactivated")

    def test_mattermost_failing_during_the_token_check_gets_502(self):
        r = self.http().rpc(PING, token=support.TOKEN_BROKEN)
        self.assertEqual(r.status, 502)
        self.assertEqual(r.json(), {"error": "Mattermost 500 on GET /users/me: The database is down"})

    def test_the_callers_token_is_what_reaches_mattermost(self):
        srv = self.http()
        srv.rpc(tool_call("whoami"), token=support.TOKEN_CAROL)
        self.assertEqual({r["headers"]["Authorization"] for r in self.fake.requests},
                         {"Bearer " + support.TOKEN_CAROL})

    def test_each_request_acts_as_its_own_user(self):
        srv = self.http()
        who = [srv.rpc(tool_call("whoami"), token=t).json()["result"]["content"][0]["text"].split("\n")[0]
               for t in (support.TOKEN_ALICE, support.TOKEN_CAROL, support.TOKEN_ALICE)]
        self.assertEqual(who, ["Acting as @alice — Alice Example", "Acting as @carol — Carol Example",
                               "Acting as @alice — Alice Example"])

    def test_a_checked_token_is_not_checked_again_for_the_next_requests(self):
        srv = self.http()
        for _ in range(3):
            self.assertEqual(srv.rpc(PING).status, 200)
        self.assertEqual([r["path"] for r in self.fake.requests], ["/api/v4/users/me"])

    def test_session_expiring_mid_call_gets_401_and_the_token_is_checked_again_next_time(self):
        srv = self.http()
        self.assertEqual(srv.rpc(PING, token=support.TOKEN_FRANK).status, 200)
        self.assert_challenge(srv.rpc(tool_call("whoami"), token=support.TOKEN_FRANK), "Mattermost session expired")
        self.assertEqual(srv.rpc(PING, token=support.TOKEN_FRANK).status, 200)
        self.assertEqual([r["path"] for r in self.fake.requests],
                         ["/api/v4/users/me", "/api/v4/users/me/teams", "/api/v4/users/me"])

    def test_tokens_never_appear_in_the_log(self):
        srv = self.http()
        srv.rpc(PING, token=support.TOKEN_UNKNOWN)
        srv.rpc(INITIALIZE)
        srv.rpc(tool_call("send_message", channel="town-square", message="hello"))
        log = "\n".join(srv.logs)
        self.assertIn("token rejected from 127.0.0.1", log)
        for token in (support.TOKEN_UNKNOWN, support.TOKEN_ALICE):
            self.assertNotIn(token, log)

    def test_http_mode_needs_no_token_of_its_own(self):
        srv = self.http(MATTERMOST_TOKEN=None)
        self.assertEqual(srv.rpc(PING).status, 200)

    def test_http_mode_refuses_to_start_without_a_public_url(self):
        run = support.run_main(server, {"MATTERMOST_URL": support.SITE}, argv=["--http"])
        self.assertEqual(run["exit"], "In http mode set MCP_PUBLIC_URL (e.g. https://chat.example.com/mcp)")


class Limits(support.ServerCase):
    def test_per_user_rate_limit_returns_429_with_retry_after(self):
        srv = self.http(MCP_RATE_LIMIT="3")
        self.assertEqual([srv.rpc(PING).status for _ in range(3)], [200, 200, 200])
        r = srv.rpc(PING)
        self.assertEqual(r.status, 429)
        self.assertEqual(r.json(), {"error": "Rate limit reached"})
        self.assertEqual(r.headers["retry-after"], "60")

    def test_rate_limit_is_per_user_not_global(self):
        srv = self.http(MCP_RATE_LIMIT="1")
        self.assertEqual(srv.rpc(PING).status, 200)
        self.assertEqual(srv.rpc(PING).status, 429)
        self.assertEqual(srv.rpc(PING, token=support.TOKEN_BOB).status, 200)

    def test_default_rate_limit_is_60_calls_per_minute_per_user(self):
        srv = self.http()
        self.assertEqual([srv.rpc(PING).status for _ in range(61)], [200] * 60 + [429])

    def test_failed_token_limit_per_ip_returns_429_after_30_attempts_in_a_minute(self):
        srv = self.http()
        statuses = [srv.rpc(PING, token=support.token_for("guess%d" % i)).status for i in range(31)]
        self.assertEqual(statuses, [401] * 30 + [429])
        r = srv.rpc(PING, token=support.token_for("guess99"))
        self.assertEqual(r.json(), {"error": "Too many attempts"})
        self.assertEqual(r.headers["retry-after"], "60")
        self.assertEqual(len(self.fake.requests), 30)            # the 31st never reached Mattermost

    def test_client_ip_is_the_last_x_forwarded_for_entry(self):
        srv = self.http()
        proxied = {"X-Forwarded-For": "198.51.100.1, 203.0.113.50"}
        for i in range(30):
            srv.rpc(PING, token=support.token_for("guess%d" % i), headers=proxied)
        # Same last hop: blocked, whatever the client puts in front of it.
        spoofed = {"X-Forwarded-For": "10.9.8.7, 203.0.113.50"}
        self.assertEqual(srv.rpc(PING, token=support.token_for("another"), headers=spoofed).status, 429)
        # Another last hop: judged on its own.
        other = {"X-Forwarded-For": "203.0.113.50, 198.51.100.1"}
        self.assertEqual(srv.rpc(PING, token=support.token_for("another"), headers=other).status, 401)
        self.assertIn("token rejected from 203.0.113.50", srv.logs)
        self.assertIn("token rejected from 198.51.100.1", srv.logs)

    def test_body_over_the_limit_returns_413_and_closes_the_connection(self):
        srv = self.http()
        r = srv.request("POST", "/mcp", {"Authorization": "Bearer " + support.TOKEN_ALICE,
                                         "Content-Length": str(server.MAX_BODY + 1)})
        self.assertEqual(r.status, 413)
        self.assertEqual(r.json(), {"error": "Request too large"})
        self.assertEqual(r.headers["connection"], "close")
        self.assertEqual(self.fake.requests, [])

    def test_the_request_limit_is_30_mb(self):
        self.assertEqual(server.MAX_BODY, 30 * 1024 * 1024)

    def test_content_length_that_is_not_a_number_returns_413(self):
        srv = self.http()
        for bad in ("abc", "-1"):
            r = srv.request("POST", "/mcp", {"Authorization": "Bearer " + support.TOKEN_ALICE, "Content-Length": bad})
            self.assertEqual(r.status, 413, bad)


class Endpoints(support.ServerCase):
    def test_landing_page_is_served_to_browsers(self):
        r = self.http().request("GET", "/mcp", {"Accept": "text/html,application/xhtml+xml"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["content-type"], "text/html; charset=utf-8")
        page = r.body.decode()
        self.assertIn('<html lang="en">', page)
        self.assertIn("<h1>Mattermost MCP connector</h1>", page)
        self.assertIn("<pre>https://chat.example.com/mcp</pre>", page)
        self.assertIn('<a href="https://chat.example.com">chat.example.com</a>', page)

    def test_landing_page_follows_the_language(self):
        srv = self.http()
        with mock.patch.object(server, "LANG", "es"):
            spanish = self.http().request("GET", "/mcp", {"Accept": "text/html"}).body.decode()
        self.assertIn('<html lang="es">', spanish)
        self.assertIn('<html lang="en">', srv.request("GET", "/mcp", {"Accept": "text/html"}).body.decode())

    def test_landing_page_escapes_the_configured_urls(self):
        srv = self.http(MATTERMOST_URL='https://chat.example.com/"><script>x</script>')
        page = srv.request("GET", "/mcp", {"Accept": "text/html"}).body.decode()
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_get_without_html_accept_returns_405_and_says_post(self):
        r = self.http().request("GET", "/mcp", {"Accept": "text/event-stream"})
        self.assertEqual(r.status, 405)
        self.assertEqual(r.headers["allow"], "POST, DELETE")
        self.assertEqual(r.json(), {"error": "This server only accepts POST (Streamable HTTP without SSE)"})

    def test_health_reports_ok_and_the_version_without_authentication(self):
        srv = self.http()
        for path in ("/health", "/mcp/health"):
            r = srv.request("GET", path)
            self.assertEqual((r.status, r.json()), (200, {"status": "ok", "version": "0.4.0"}), path)
        self.assertEqual(self.fake.requests, [])

    def test_protected_resource_metadata_is_served_on_both_well_known_paths(self):
        srv = self.http()
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            r = srv.request("GET", path)
            self.assertEqual(r.status, 200, path)
            self.assertEqual(r.json(), {
                "resource": "https://chat.example.com/mcp",
                "authorization_servers": ["https://chat.example.com"],
                "scopes_supported": ["user"],
                "bearer_methods_supported": ["header"],
                "resource_name": "Mattermost",
                "resource_documentation": "https://chat.example.com/mcp"}, path)
            self.assertEqual(r.headers["access-control-allow-origin"], "*")

    def test_authorization_server_is_the_public_mattermost_url_not_the_internal_one(self):
        r = self.http().request("GET", "/.well-known/oauth-protected-resource")
        self.assertEqual(r.json()["authorization_servers"], [support.SITE])
        self.assertNotIn("127.0.0.1", r.body.decode())

    def test_endpoint_path_and_metadata_follow_the_public_url(self):
        srv = self.http(MCP_PUBLIC_URL="https://chat.example.com/tools/mattermost/")
        self.assertEqual(srv.request("POST", "/tools/mattermost", {"Authorization": "Bearer " + support.TOKEN_ALICE},
                                     json.dumps(PING)).status, 200)
        self.assertEqual(srv.rpc(PING).status, 404)
        r = srv.request("GET", "/.well-known/oauth-protected-resource/tools/mattermost")
        self.assertEqual(r.json()["resource"], "https://chat.example.com/tools/mattermost")

    def test_options_returns_the_cors_headers(self):
        r = self.http().request("OPTIONS", "/mcp", {"Origin": "https://client.example.com",
                                                    "Access-Control-Request-Method": "POST"})
        self.assertEqual(r.status, 204)
        self.assertEqual(r.body, b"")
        self.assertEqual(r.headers["access-control-allow-origin"], "*")
        self.assertEqual(r.headers["access-control-allow-methods"], "GET, POST, DELETE, OPTIONS")
        self.assertEqual(r.headers["access-control-allow-headers"],
                         "Authorization, Content-Type, Mcp-Session-Id, Mcp-Protocol-Version")
        self.assertEqual(r.headers["access-control-expose-headers"], "Mcp-Session-Id, WWW-Authenticate")

    def test_cors_headers_come_with_answers_and_with_the_401_challenge(self):
        srv = self.http()
        for r in (srv.rpc(PING), srv.rpc(PING, token=None)):
            self.assertEqual(r.headers["access-control-allow-origin"], "*")
            self.assertEqual(r.headers["access-control-expose-headers"], "Mcp-Session-Id, WWW-Authenticate")

    def test_session_id_is_sent_only_on_initialize(self):
        srv = self.http()
        first, second = srv.rpc(INITIALIZE), srv.rpc(INITIALIZE)
        self.assertRegex(first.headers["mcp-session-id"], r"^[0-9a-f]{32}$")
        self.assertNotEqual(first.headers["mcp-session-id"], second.headers["mcp-session-id"])
        for payload in (PING, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, tool_call("whoami"),
                        {"jsonrpc": "2.0", "method": "notifications/initialized"}):
            self.assertNotIn("mcp-session-id", srv.rpc(payload).headers)

    def test_session_start_is_logged_with_user_ip_and_client_name(self):
        srv = self.http()
        srv.rpc(INITIALIZE, headers={"X-Forwarded-For": "203.0.113.50"})
        self.assertEqual(srv.logs[1:], ["session started by @alice from 203.0.113.50 (test-client)"])

    def test_notification_returns_202_with_no_body(self):
        r = self.http().rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((r.status, r.body), (202, b""))

    def test_invalid_json_returns_400_with_a_parse_error(self):
        r = self.http().request("POST", "/mcp", {"Authorization": "Bearer " + support.TOKEN_ALICE}, "{not json")
        self.assertEqual(r.status, 400)
        self.assertEqual(r.json(), {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}})

    def test_batch_is_answered_with_an_array(self):
        r = self.http().rpc([PING, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                             dict(PING, id=2)])
        self.assertEqual(r.json(), [{"jsonrpc": "2.0", "id": 1, "result": {}}, {"jsonrpc": "2.0", "id": 2, "result": {}}])

    def test_unknown_paths_return_404(self):
        srv = self.http()
        self.assertEqual(srv.request("GET", "/admin").status, 404)
        r = srv.request("POST", "/admin", {"Authorization": "Bearer " + support.TOKEN_ALICE}, json.dumps(PING))
        self.assertEqual((r.status, r.json()), (404, {"error": "not found"}))
        self.assertEqual(self.fake.requests, [])

    def test_delete_ends_a_session_with_204(self):
        srv = self.http()
        self.assertEqual(srv.request("DELETE", "/mcp").status, 204)
        self.assertEqual(srv.request("DELETE", "/other").status, 404)

    def test_answers_are_never_cacheable_nor_sniffable(self):
        srv = self.http()
        for r in (srv.rpc(PING), srv.rpc(PING, token=None), srv.request("GET", "/health"),
                  srv.request("GET", "/mcp", {"Accept": "text/html"})):
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")

    def test_answers_do_not_reveal_the_python_version(self):
        r = self.http().request("GET", "/health")
        self.assertEqual(r.headers["server"].strip(), "mattermost-mcp")

    def test_answers_carry_unescaped_unicode(self):
        r = self.http().rpc(tool_call("read_messages", channel="town-square"))
        self.assertIn("ñ and 🎉".encode(), r.body)

    def test_a_connection_can_be_reused_for_several_requests(self):
        srv = self.http()
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=30)
        self.addCleanup(conn.close)
        headers = {"Authorization": "Bearer " + support.TOKEN_ALICE, "Content-Type": "application/json"}
        for i in range(3):
            conn.request("POST", "/mcp", json.dumps(dict(PING, id=i)), headers)
            answer = conn.getresponse()
            self.assertEqual(json.loads(answer.read()), {"jsonrpc": "2.0", "id": i, "result": {}})
        # An unauthenticated request with a body must not poison the next one on the same connection.
        conn.request("POST", "/mcp", json.dumps(PING), {"Content-Type": "application/json"})
        answer = conn.getresponse()
        answer.read()
        self.assertEqual(answer.status, 401)
        conn.request("POST", "/mcp", json.dumps(PING), headers)
        answer = conn.getresponse()
        self.assertEqual((answer.status, json.loads(answer.read())), (200, {"jsonrpc": "2.0", "id": 1, "result": {}}))


class ToolsOverHttp(support.ServerCase):
    def text(self, r):
        self.assertEqual(r.status, 200)
        return r.json()["result"]["content"][0]["text"]

    def test_local_paths_are_refused_in_http_mode(self):
        srv = self.http()
        r = srv.rpc(tool_call("send_message", channel="town-square", message="x", files=["/etc/hosts", __file__]))
        self.assertEqual(self.text(r), "Error: On this server attachments are sent as {filename, content_base64}")
        self.assertTrue(r.json()["result"]["isError"])
        self.assertEqual(self.sent("POST", "/api/v4/files"), [])
        self.assertEqual(self.sent("POST", "/api/v4/posts"), [])

    def test_http_mode_lists_attachments_as_filename_plus_base64(self):
        tools = self.http().rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
        send = [t for t in tools if t["name"] == "send_message"][0]
        self.assertEqual(send["inputSchema"]["properties"]["files"]["items"]["required"],
                         ["filename", "content_base64"])

    def test_base64_attachment_is_uploaded_over_http(self):
        srv = self.http()
        r = srv.rpc(tool_call("send_message", channel="town-square", message="see file",
                              files=[{"filename": "note.txt", "content_base64": "aGVsbG8="}]))
        self.assertTrue(self.text(r).startswith("Sent to ~town-square as @alice."))
        self.assertEqual(self.fake.files[support.mmid("newfile", 1)]["content"], b"hello")

    def test_sending_logs_who_and_where_but_never_the_text(self):
        srv = self.http()
        srv.rpc(tool_call("send_message", channel="@bob", message="TOP SECRET CONTENT"))
        self.assertEqual(srv.logs[1:], ["send_message by @alice -> @bob (post %s)" % support.mmid("newpost", 1)])

    def test_read_only_mode_hides_and_refuses_the_write_tools_over_http(self):
        srv = self.http(MATTERMOST_READ_ONLY="1")
        tools = srv.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
        self.assertNotIn("send_message", [t["name"] for t in tools])
        r = srv.rpc(tool_call("send_message", channel="town-square", message="x"))
        self.assertEqual(self.text(r), "Error: Unknown or disabled tool: send_message")
        self.assertEqual(self.sent("POST", "/api/v4/posts"), [])

    def test_find_people_follows_the_people_path_over_http(self):
        without, with_path = self.http(), self.http(MATTERMOST_PEOPLE_PATH=support.PEOPLE_PATH)
        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        self.assertNotIn("find_people", [t["name"] for t in without.rpc(listing).json()["result"]["tools"]])
        self.assertIn("find_people", [t["name"] for t in with_path.rpc(listing).json()["result"]["tools"]])
        self.assertEqual(self.text(without.rpc(tool_call("find_people", query="alice"))),
                         "Error: Unknown or disabled tool: find_people")
        self.assertTrue(self.text(with_path.rpc(tool_call("find_people", query="alice"))).startswith("1 result(s):"))

    def test_signature_and_default_team_come_from_the_environment(self):
        srv = self.http(MATTERMOST_SIGNATURE="_(via agent)_", MATTERMOST_TEAM="second")
        srv.rpc(tool_call("send_message", channel="town-square", message="hi"), token=support.TOKEN_CAROL)
        (post,) = [r["json"] for r in self.sent("POST", "/api/v4/posts")]
        self.assertEqual(post, {"channel_id": support.SECOND_TOWN, "message": "hi\n\n_(via agent)_"})


if __name__ == "__main__":
    unittest.main()
