"""JSON-RPC 2.0 / MCP rules, common to both modes, and the stdio transport."""

import json
import unittest
from unittest import mock

import support
from support import server


class JsonRpc(support.ServerCase):
    def test_initialize_echoes_a_supported_protocol_version(self):
        for version in ("2025-06-18", "2025-03-26", "2024-11-05"):
            result = self.rpc("initialize", {"protocolVersion": version})["result"]
            self.assertEqual(result["protocolVersion"], version)

    def test_initialize_answers_the_latest_protocol_when_the_requested_one_is_unknown(self):
        for params in ({"protocolVersion": "1999-01-01"}, {}, None):
            result = self.rpc("initialize", params)["result"]
            self.assertEqual(result["protocolVersion"], "2025-06-18")

    def test_initialize_reports_server_capabilities_and_instructions(self):
        result = self.rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(result["serverInfo"], {"name": "mattermost-mcp", "version": "0.4.0"})
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertTrue(result["instructions"].startswith("Mattermost connector. Everything you send goes out"))

    def test_initialize_needs_no_call_to_mattermost(self):
        self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.rpc("tools/list")
        self.assertEqual(self.fake.requests, [])

    def test_ping_returns_an_empty_result(self):
        self.assertEqual(self.rpc("ping", id=7), {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_response_echoes_the_request_id_whatever_its_type(self):
        for request_id in (0, 42, "abc", "0"):
            self.assertEqual(self.rpc("ping", id=request_id)["id"], request_id)

    def test_tools_list_returns_each_tool_with_description_schema_and_annotations(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["whoami", "list_channels", "search_users", "read_messages", "read_thread",
                          "search_messages", "send_message", "edit_message", "add_reaction"])
        for tool in tools:
            self.assertTrue(tool["description"])
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertIn("readOnlyHint", tool["annotations"])

    def test_only_the_tools_that_write_are_not_marked_read_only(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        writers = sorted(t["name"] for t in tools if not t["annotations"]["readOnlyHint"])
        self.assertEqual(writers, ["add_reaction", "edit_message", "send_message"])

    def test_tools_call_returns_text_content_and_is_error_false(self):
        resp = self.rpc("tools/call", {"name": "whoami", "arguments": {}}, id=3)
        self.assertEqual(resp["jsonrpc"], "2.0")
        self.assertEqual(resp["id"], 3)
        self.assertEqual(resp["result"]["isError"], False)
        self.assertEqual([c["type"] for c in resp["result"]["content"]], ["text"])
        self.assertIn("Acting as @alice", resp["result"]["content"][0]["text"])

    def test_tools_call_without_arguments_works_for_tools_that_need_none(self):
        resp = self.rpc("tools/call", {"name": "whoami"})
        self.assertFalse(resp["result"]["isError"])

    def test_a_failing_tool_is_an_is_error_result_not_a_protocol_error(self):
        resp = self.rpc("tools/call", {"name": "read_messages", "arguments": {"channel": "does-not-exist"}})
        self.assertNotIn("error", resp)
        self.assertTrue(resp["result"]["isError"])
        self.assertEqual(resp["result"]["content"][0]["text"],
                         "Error: Cannot find channel 'does-not-exist' (or you are not a member)")

    def test_unknown_tool_is_an_is_error_result(self):
        self.assertEqual(self.err("delete_everything"), "Error: Unknown or disabled tool: delete_everything")

    def test_wrong_tool_arguments_are_an_is_error_result(self):
        self.assertTrue(self.err("whoami", {"unexpected": 1}).startswith("Error: "))
        self.assertTrue(self.err("read_messages", {}).startswith("Error: "))
        self.assertEqual(self.fake.requests, [])

    def test_unknown_method_returns_method_not_found(self):
        resp = self.rpc("tools/destroy", id=9)
        self.assertEqual(resp, {"jsonrpc": "2.0", "id": 9,
                                "error": {"code": -32601, "message": "Method not supported: tools/destroy"}})

    def test_resources_and_prompts_lists_are_empty(self):
        self.assertEqual(self.rpc("resources/list")["result"], {"resources": []})
        self.assertEqual(self.rpc("prompts/list")["result"], {"prompts": []})

    def test_notification_without_id_gets_no_response(self):
        tools = self.tools()
        self.assertIsNone(server.handle_payload({"jsonrpc": "2.0", "method": "notifications/initialized"}, tools))
        # Even one that looks like a request: without an id nothing is answered, and nothing is run.
        self.assertIsNone(server.handle_payload(
            {"jsonrpc": "2.0", "method": "tools/call",
             "params": {"name": "send_message", "arguments": {"channel": "town-square", "message": "x"}}}, tools))
        self.assertEqual(self.fake.requests, [])

    def test_batch_gets_one_response_per_request_and_none_for_notifications(self):
        batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "nope"},
                 {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "whoami"}}]
        out = server.handle_payload(batch, self.tools())
        self.assertEqual([r["id"] for r in out], [1, 2, 3])
        self.assertEqual(out[0]["result"], {})
        self.assertEqual(out[1]["error"]["code"], -32601)
        self.assertFalse(out[2]["result"]["isError"])

    def test_batch_of_notifications_gets_no_response(self):
        batch = [{"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "method": "notifications/cancelled"}]
        self.assertIsNone(server.handle_payload(batch, self.tools()))

    def test_message_that_is_not_an_object_is_an_invalid_request(self):
        for payload in (5, "text", None, True):
            self.assertEqual(server.handle_payload(payload, self.tools()),
                             {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
        out = server.handle_payload([7, {"jsonrpc": "2.0", "id": 1, "method": "ping"}], self.tools())
        self.assertEqual([r.get("error", {}).get("code") for r in out], [-32600, None])

    def test_unexpected_failure_is_an_internal_error_that_gives_no_details(self):
        tools = self.tools()
        with mock.patch.object(tools, "list", side_effect=RuntimeError("detail that stays on the server")):
            resp = self.rpc("tools/list", tools=tools, id=4)
        self.assertEqual(resp, {"jsonrpc": "2.0", "id": 4, "error": {"code": -32603, "message": "Internal error"}})
        self.assertEqual(self.logs, ["internal error: RuntimeError('detail that stays on the server')"])


class Stdio(support.ServerCase):
    """One JSON message per line on stdin, one per line on stdout, logs on stderr."""

    def run_lines(self, lines, **env):
        lines = [line if isinstance(line, str) else json.dumps(line) for line in lines]
        return support.run_main(server, self.env(**env), lines=lines, fake=self.fake)

    def outputs(self, lines, **env):
        return [None if s["raw"] is None else json.loads(s["raw"]) for s in self.run_lines(lines, **env)["steps"]]

    def test_each_request_line_gets_one_response_line(self):
        out = self.outputs([{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "whoami"}}])
        self.assertEqual([o["id"] for o in out], [1, 2, 3])
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "mattermost-mcp")
        self.assertIn("Acting as @alice", out[2]["result"]["content"][0]["text"])

    def test_invalid_json_returns_a_parse_error_and_the_server_keeps_serving(self):
        out = self.outputs(["{this is not json", {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
        self.assertEqual(out[0], {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}})
        self.assertEqual(out[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_blank_lines_are_ignored(self):
        out = self.outputs(["", "   ", {"jsonrpc": "2.0", "id": 1, "method": "ping"}])
        self.assertEqual(out, [None, None, {"jsonrpc": "2.0", "id": 1, "result": {}}])

    def test_notifications_write_nothing(self):
        out = self.outputs([{"jsonrpc": "2.0", "method": "notifications/initialized"},
                            [{"jsonrpc": "2.0", "method": "notifications/cancelled"}]])
        self.assertEqual(out, [None, None])

    def test_a_batch_line_is_answered_with_one_array_line(self):
        out = self.outputs([[{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                             {"jsonrpc": "2.0", "id": 2, "method": "ping"}]])
        self.assertEqual(out, [[{"jsonrpc": "2.0", "id": 1, "result": {}}, {"jsonrpc": "2.0", "id": 2, "result": {}}]])

    def test_output_lines_are_compact_json_with_unescaped_unicode(self):
        run = self.run_lines([{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "read_messages", "arguments": {"channel": "town-square"}}}])
        raw = run["steps"][0]["raw"]
        self.assertIn("ñ and 🎉", raw)
        self.assertNotIn("\\u", raw)
        self.assertEqual(raw, json.dumps(json.loads(raw), ensure_ascii=False))

    def test_rejected_token_is_reported_as_a_tool_error_with_the_request_id(self):
        out = self.outputs([{"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "whoami"}},
                            {"jsonrpc": "2.0", "id": 6, "method": "ping"}],
                           MATTERMOST_TOKEN=support.TOKEN_UNKNOWN)
        self.assertEqual(out[0], {"jsonrpc": "2.0", "id": 5, "result": {
            "content": [{"type": "text", "text": "Error: Mattermost session invalid or expired"}], "isError": True}})
        self.assertEqual(out[1]["result"], {})

    def test_stdio_mode_offers_local_file_paths_for_attachments(self):
        out = self.outputs([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
        send = [t for t in out[0]["result"]["tools"] if t["name"] == "send_message"][0]
        self.assertEqual(send["inputSchema"]["properties"]["files"]["items"], {"type": "string"})

    def test_the_token_comes_from_the_environment_and_goes_to_mattermost(self):
        self.outputs([{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "whoami"}}],
                     MATTERMOST_TOKEN=support.TOKEN_CAROL)
        self.assertEqual({r["headers"]["Authorization"] for r in self.fake.requests},
                         {"Bearer " + support.TOKEN_CAROL})

    def test_api_calls_go_to_mattermost_api_url_and_links_use_mattermost_url(self):
        out = self.outputs([{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "send_message", "arguments": {"channel": "town-square", "message": "hi"}}}])
        self.assertTrue(self.fake.requests)                      # the fake is MATTERMOST_API_URL
        self.assertIn("Link: https://chat.example.com/main/pl/", out[0]["result"]["content"][0]["text"])

    def test_readiness_goes_to_the_log_not_to_stdout(self):
        run = self.run_lines([])
        self.assertEqual(run["startup_log"], ["stdio mode ready"])
        self.assertEqual(run["steps"], [])
        self.assertIsNone(run["exit"])

    def test_missing_mattermost_url_exits_with_a_message(self):
        run = support.run_main(server, {"MATTERMOST_TOKEN": support.TOKEN_ALICE})
        self.assertEqual(run["exit"], "MATTERMOST_URL is missing")

    def test_missing_mattermost_token_exits_with_a_message(self):
        run = support.run_main(server, {"MATTERMOST_URL": support.SITE})
        self.assertEqual(run["exit"], "MATTERMOST_TOKEN is missing")


if __name__ == "__main__":
    unittest.main()
