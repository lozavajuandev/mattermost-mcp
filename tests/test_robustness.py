"""Malformed or hostile input never crashes the server, forges a log line or turns into an internal error."""

import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import support
from support import server

PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
INVALID_REQUEST = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}


def initialize(params):
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}


class MalformedRequests(support.ServerCase):
    def test_params_that_are_not_an_object_are_invalid_params_not_an_internal_error(self):
        for method in ("initialize", "tools/call", "tools/list"):
            for params in ("text", 5, ["a"], True):
                with self.subTest(method=method, params=params):
                    self.assertEqual(self.rpc(method, params),
                                     {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Invalid params"}})
        self.assertEqual(self.logs, [], "bad input from a client is not an internal error worth a log line")

    def test_an_empty_batch_is_an_invalid_request(self):
        # JSON-RPC 2.0: an empty array gets one error object, not silence.
        self.assertEqual(server.handle_payload([], self.tools()), INVALID_REQUEST)

    def test_http_answers_an_empty_batch_instead_of_accepting_it(self):
        r = self.http().request("POST", "/mcp", {"Authorization": "Bearer " + support.TOKEN_ALICE}, "[]")
        self.assertEqual((r.status, r.json()), (200, INVALID_REQUEST))

    def test_http_initialize_with_params_that_are_not_an_object_is_answered_and_the_server_keeps_serving(self):
        srv = self.http()
        for params in ("text", 5, ["a"]):
            with self.subTest(params=params):
                r = srv.rpc(initialize(params))
                self.assertEqual(r.status, 200)
                self.assertEqual(r.json()["error"]["code"], -32602)
        self.assertEqual(srv.rpc(PING).status, 200)

    def test_http_initialize_with_client_info_that_is_not_an_object_still_starts_the_session(self):
        srv = self.http()
        for client_info in ("text", 5, ["a"], None, {"name": 7}, {"name": {"a": 1}}, {"name": ""}, {}):
            with self.subTest(client_info=client_info):
                del srv.logs[1:]
                r = srv.rpc(initialize({"protocolVersion": "2025-06-18", "clientInfo": client_info}),
                            headers={"X-Forwarded-For": "203.0.113.50"})
                self.assertEqual(r.status, 200)
                self.assertEqual(r.json()["result"]["serverInfo"]["name"], "mattermost-mcp")
                self.assertEqual(srv.logs[1:], ["session started by @alice from 203.0.113.50 (?)"])


class BatchesAndTheRateLimit(support.ServerCase):
    CALL = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "list_channels", "arguments": {}}}

    def test_a_batch_counts_as_many_calls_as_messages_it_carries(self):
        srv = self.http(MCP_RATE_LIMIT="5")
        batch = [dict(PING, id=i) for i in (1, 2, 3)]
        self.assertEqual(srv.rpc(batch).status, 200)
        r = srv.rpc(batch)
        self.assertEqual((r.status, r.json()), (429, {"error": "Rate limit reached"}))
        self.assertEqual(r.headers["retry-after"], "60")

    def test_notifications_in_a_batch_count_too(self):
        srv = self.http(MCP_RATE_LIMIT="3")
        note = {"jsonrpc": "2.0", "method": "notifications/cancelled"}
        self.assertEqual(srv.rpc([note, note, note, note]).status, 429)

    def test_a_batch_over_the_limit_is_refused_whole_before_any_call_to_mattermost(self):
        srv = self.http(MCP_RATE_LIMIT="3")
        self.assertEqual(srv.rpc(PING).status, 200)   # signs in: from here on the user is cached
        before = len(self.fake.requests)
        r = srv.rpc([dict(self.CALL, id=i) for i in (1, 2, 3, 4)])
        self.assertEqual(r.status, 429)
        self.assertEqual(len(self.fake.requests), before)

    def test_a_batch_within_the_limit_is_served(self):
        srv = self.http(MCP_RATE_LIMIT="3")
        r = srv.rpc([dict(self.CALL, id=i) for i in (1, 2, 3)])
        self.assertEqual(r.status, 200)
        self.assertEqual([m["result"]["isError"] for m in r.json()], [False, False, False])
        self.assertEqual(srv.rpc(PING).status, 429)

    def test_the_limit_of_one_user_is_not_spent_by_the_batch_of_another(self):
        srv = self.http(MCP_RATE_LIMIT="3")
        self.assertEqual(srv.rpc([dict(PING, id=i) for i in (1, 2, 3)]).status, 200)
        self.assertEqual(srv.rpc(PING, token=support.TOKEN_BOB).status, 200)


class DeepJson(support.ServerCase):
    NESTED = "[" * 200000 + "]" * 200000

    def test_http_answers_json_nested_too_deep_as_invalid_json_and_keeps_serving(self):
        srv = self.http()
        r = srv.request("POST", "/mcp", {"Authorization": "Bearer " + support.TOKEN_ALICE}, self.NESTED)
        self.assertEqual(r.status, 400)
        self.assertEqual(r.json()["error"], {"code": -32700, "message": "Invalid JSON"})
        self.assertEqual(srv.rpc(PING).status, 200)

    def test_stdio_answers_json_nested_too_deep_as_invalid_json_and_keeps_reading(self):
        run = support.run_main(server, self.env(), lines=[self.NESTED, json.dumps(PING)], fake=self.fake)
        answers = [json.loads(step["raw"]) for step in run["steps"]]
        self.assertEqual(answers, [{"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}},
                                   {"jsonrpc": "2.0", "id": 1, "result": {}}])


class DotSegments(support.ServerCase):
    def test_a_name_that_is_a_dot_segment_is_never_sent(self):
        # "." and ".." mean "here" and "one level up" in a URL path, however they are encoded.
        for ref in ("@..", "@.", "main/..", "main/.", "..", ".", "~.."):
            with self.subTest(ref=ref):
                self.assertTrue(self.err("read_messages", {"channel": ref}).startswith("Error: "))
        for r in self.fake.requests:
            self.assertNotIn(r["path"].rsplit("/", 1)[1], (".", ".."), r["path"])

    def test_a_user_called_dot_dot_is_reported_as_missing(self):
        self.assertEqual(self.err("send_message", {"channel": "@..", "message": "x"}), "Error: User @.. does not exist")
        self.assertEqual(self.sent("POST", "/api/v4/posts"), [])


class WrongArgumentTypes(support.ServerCase):
    def test_an_argument_of_the_wrong_type_is_a_tool_error_not_an_internal_error(self):
        for name, arguments in (("add_reaction", {"post_id": support.post_id(1), "emoji": 5}),
                                ("search_users", {"query": 5}),
                                ("read_messages", {"channel": 5}),
                                ("send_message", {"channel": ["a"], "message": "x"})):
            with self.subTest(tool=name, arguments=arguments):
                self.assertTrue(self.call(name, arguments)["isError"])
        self.assertEqual(self.logs, [], "a mistake of the caller is not an internal error worth a log line")
        self.assertEqual(self.sent("POST", "/api/v4/posts"), [])


class WrongUpstream(support.ServerCase):
    """MATTERMOST_API_URL that reaches something other than the Mattermost API, or a Mattermost that
    goes away in the middle of an answer."""

    NOT_JSON = ("Mattermost did not answer with JSON ({what}). "
                "Check MATTERMOST_URL and MATTERMOST_API_URL.")

    def web_page(self):
        class Page(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = b"<html><body>Sign in</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(support.stop_quickly, httpd, thread)
        return "http://127.0.0.1:%d" % httpd.server_address[1]

    def hangs_up(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        self.addCleanup(listener.close)

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                conn.recv(65536)
                conn.close()

        threading.Thread(target=serve, daemon=True).start()
        return "http://127.0.0.1:%d" % listener.getsockname()[1]

    def tools_at(self, api_url, **kw):
        return server.Tools(server.Mattermost(support.SITE, support.TOKEN_ALICE, api_url=api_url), **kw)

    def test_a_tool_reports_an_answer_that_is_not_json(self):
        text = self.err("whoami", {}, self.tools_at(self.web_page()))
        self.assertEqual(text, "Error: " + self.NOT_JSON.format(what="GET /users/me"))
        self.assertEqual(self.logs, [])

    def test_the_directory_reports_an_answer_that_is_not_json(self):
        tools = self.tools_at(self.web_page(), people_path=support.PEOPLE_PATH)
        text = self.err("find_people", {"query": "alice"}, tools)
        self.assertEqual(text, "Error: " + self.NOT_JSON.format(what="GET " + support.PEOPLE_PATH))
        self.assertEqual(self.logs, [])

    def test_http_sign_in_answers_502_when_the_answer_is_not_json(self):
        srv = self.http(MATTERMOST_API_URL=self.web_page())
        r = srv.rpc(PING)
        self.assertEqual((r.status, r.json()), (502, {"error": self.NOT_JSON.format(what="GET /users/me")}))

    def test_a_tool_reports_a_connection_that_is_cut(self):
        text = self.err("whoami", {}, self.tools_at(self.hangs_up()))
        self.assertTrue(text.startswith("Error: Could not connect to Mattermost: "), text)
        self.assertEqual(self.logs, [])

    def test_the_directory_reports_a_connection_that_is_cut(self):
        tools = self.tools_at(self.hangs_up(), people_path=support.PEOPLE_PATH)
        text = self.err("find_people", {"query": "alice"}, tools)
        self.assertTrue(text.startswith("Error: Could not connect to Mattermost: "), text)
        self.assertEqual(self.logs, [])

    def test_http_sign_in_answers_502_when_the_connection_is_cut(self):
        srv = self.http(MATTERMOST_API_URL=self.hangs_up())
        r = srv.rpc(PING)
        self.assertEqual(r.status, 502)
        self.assertTrue(r.json()["error"].startswith("Could not connect to Mattermost: "), r.json())


class AuthCacheForgets(unittest.TestCase):
    def test_an_expired_entry_is_removed_when_it_is_looked_up(self):
        cache = server.AuthCache(ttl=0.01)
        cache.put("hash", {"id": "u1"})
        time.sleep(0.05)
        self.assertIsNone(cache.get("hash"))
        self.assertEqual(cache.data, {})

    def test_a_new_entry_removes_the_ones_that_expired(self):
        cache = server.AuthCache(ttl=0.01)
        cache.put("old", {"id": "u1"})
        time.sleep(0.05)
        cache.ttl = 60
        cache.put("new", {"id": "u2"})
        self.assertEqual(sorted(cache.data), ["new"])
        self.assertEqual(cache.get("new"), {"id": "u2"})


class LogLines(support.ServerCase):
    def session_log(self, name):
        srv = self.http()
        r = srv.rpc(initialize({"protocolVersion": "2025-06-18", "clientInfo": {"name": name}}),
                    headers={"X-Forwarded-For": "203.0.113.50"})
        self.assertEqual(r.status, 200)
        self.assertEqual(len(srv.logs), 2, srv.logs)
        return srv.logs[1]

    def test_a_client_name_cannot_start_a_new_log_line(self):
        forged = "x)\n[mattermost-mcp] session started by @admin from 198.51.100.1 (evil"
        for separator in ("\n", "\r", "\r\n", "\u2028", "\u2029", "\x0b", "\x0c", "\x85"):
            with self.subTest(separator=repr(separator)):
                line = self.session_log(forged.replace("\n", separator))
                self.assertEqual(line.splitlines(), [line], "the log entry must stay on one line")
                self.assertTrue(line.startswith("session started by @alice from 203.0.113.50 ("), line)

    def test_a_client_name_cannot_carry_terminal_control_characters(self):
        line = self.session_log("nice\x1b[2J\x1b[31mclient\x00\x07")
        self.assertTrue(all(ch.isprintable() for ch in line), repr(line))
        self.assertIn("nice", line)

    def test_a_long_client_name_is_cut(self):
        line = self.session_log("a" * 5000)
        self.assertEqual(line, "session started by @alice from 203.0.113.50 (%s)" % ("a" * 60))

    def test_an_ordinary_client_name_is_logged_as_it_is(self):
        self.assertEqual(self.session_log("Claude Desktop 1.2 (macOS) café"),
                         "session started by @alice from 203.0.113.50 (Claude Desktop 1.2 (macOS) café)")


class DirectoryFailures(support.ServerCase):
    def test_a_directory_that_cannot_be_reached_is_a_clear_tool_error(self):
        mm = server.Mattermost(support.SITE, support.TOKEN_ALICE, api_url="http://127.0.0.1:1")
        tools = server.Tools(mm, people_path=support.PEOPLE_PATH)
        text = self.err("find_people", {"query": "alice"}, tools)
        self.assertTrue(text.startswith("Error: Could not connect to Mattermost: "), text)
        self.assertEqual(self.logs, [])


class PublicUrl(support.ServerCase):
    def test_a_public_url_without_a_path_is_served_and_announced_at_mcp(self):
        # The endpoint, the OAuth resource and the landing page must all name the same URL.
        srv = self.http(MCP_PUBLIC_URL="https://mcp.example.com")
        self.assertEqual(srv.rpc(PING).status, 200)
        metadata = srv.request("GET", "/.well-known/oauth-protected-resource/mcp").json()
        self.assertEqual(metadata["resource"], "https://mcp.example.com/mcp")
        self.assertEqual(metadata["resource_documentation"], "https://mcp.example.com/mcp")
        challenge = srv.rpc(PING, token=None).headers["www-authenticate"]
        self.assertIn('resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"', challenge)
        page = srv.request("GET", "/mcp", {"Accept": "text/html"}).body.decode()
        self.assertIn("https://mcp.example.com/mcp", page)


class StdioEncoding(unittest.TestCase):
    """MCP's stdio transport is UTF-8 whatever the locale of the machine says."""

    @classmethod
    def setUpClass(cls):
        cls.fake = support.FakeMattermost()
        cls.addClassCleanup(cls.fake.stop)

    def run_server(self, messages, **env):
        import os
        import subprocess
        import sys
        full = {k: v for k, v in os.environ.items() if not k.startswith(("MATTERMOST_", "MCP_", "PYTHON"))}
        full.update({"MATTERMOST_URL": support.SITE, "MATTERMOST_API_URL": self.fake.url,
                     "MATTERMOST_TOKEN": support.TOKEN_ALICE, "no_proxy": "*"})
        full.update(env)
        data = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages).encode("utf-8")
        return subprocess.run([sys.executable, str(support.SERVER_PATH)], input=data, env=full,
                              capture_output=True, timeout=60)

    def test_an_emoji_survives_a_stdout_that_is_not_utf8(self):
        # A Windows console or a C locale: Python would pick cp1252 or ASCII for the pipes.
        echo = {"jsonrpc": "2.0", "id": "🙂 señal", "method": "ping"}
        for encoding in ("cp1252", "ascii", "latin-1"):
            with self.subTest(encoding=encoding):
                done = self.run_server([echo, {"jsonrpc": "2.0", "id": 2, "method": "ping"}],
                                       PYTHONIOENCODING=encoding)
                self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
                lines = done.stdout.decode("utf-8").splitlines()
                self.assertEqual([json.loads(line) for line in lines],
                                 [{"jsonrpc": "2.0", "id": "🙂 señal", "result": {}},
                                  {"jsonrpc": "2.0", "id": 2, "result": {}}])


if __name__ == "__main__":
    unittest.main()
