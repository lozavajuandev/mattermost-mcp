"""End to end: the real file, started as a separate process, the way an MCP client starts it."""

import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.request

import support

INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
WHOAMI = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "whoami", "arguments": {}}}


class CommandLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = support.FakeMattermost()
        cls.addClassCleanup(cls.fake.stop)

    def setUp(self):
        self.fake.reset()

    def env(self, **extra):
        # The caller's environment (the interpreter may need it to start), minus any server settings.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MATTERMOST_", "MCP_"))}
        env.update({"MATTERMOST_URL": support.SITE, "MATTERMOST_API_URL": self.fake.url,
                    "MATTERMOST_TOKEN": support.TOKEN_ALICE, "no_proxy": "*"})
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def run_server(self, *args, messages=(), **env):
        text = "".join(json.dumps(m) + "\n" for m in messages)
        return subprocess.run([sys.executable, str(support.SERVER_PATH), *args], input=text, env=self.env(**env),
                              capture_output=True, encoding="utf-8", timeout=60)

    def answers(self, done):
        return [json.loads(line) for line in done.stdout.splitlines()]

    def test_stdio_process_answers_in_english_by_default(self):
        done = self.run_server(messages=[INITIALIZE, TOOLS_LIST, WHOAMI])
        self.assertEqual(done.returncode, 0, done.stderr)
        init, tools, who = self.answers(done)
        self.assertEqual(init["result"]["serverInfo"], {"name": "mattermost-mcp", "version": "0.4.0"})
        self.assertTrue(init["result"]["instructions"].startswith("Mattermost connector."))
        self.assertEqual(tools["result"]["tools"][0]["description"],
                         "Returns the Mattermost user this connector acts on behalf of, and their teams.")
        self.assertTrue(who["result"]["content"][0]["text"].startswith("Acting as @alice"))
        self.assertEqual(done.stderr.splitlines(), ["[mattermost-mcp] stdio mode ready"])

    def test_stdio_process_answers_in_spanish_with_mcp_lang_es(self):
        done = self.run_server(messages=[INITIALIZE, TOOLS_LIST, WHOAMI], MCP_LANG="es")
        self.assertEqual(done.returncode, 0, done.stderr)
        init, tools, who = self.answers(done)
        self.assertTrue(init["result"]["instructions"].startswith("Conector de Mattermost."))
        self.assertEqual(tools["result"]["tools"][0]["description"],
                         "Devuelve el usuario de Mattermost en cuyo nombre actúa este conector y sus equipos.")
        self.assertTrue(who["result"]["content"][0]["text"].startswith("Actúo como @alice"))
        self.assertEqual(done.stderr.splitlines(), ["[mattermost-mcp] modo stdio listo"])

    def test_unknown_mcp_lang_value_falls_back_to_english(self):
        done = self.run_server(messages=[INITIALIZE], MCP_LANG="fr")
        self.assertTrue(self.answers(done)[0]["result"]["instructions"].startswith("Mattermost connector."))

    def test_stdout_carries_only_json_lines(self):
        done = self.run_server(messages=[INITIALIZE, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                         TOOLS_LIST])
        self.assertEqual([a["id"] for a in self.answers(done)], [1, 2])

    def test_find_people_appears_only_with_mattermost_people_path(self):
        without = self.answers(self.run_server(messages=[TOOLS_LIST]))[0]["result"]["tools"]
        with_path = self.answers(self.run_server(messages=[TOOLS_LIST],
                                                 MATTERMOST_PEOPLE_PATH=support.PEOPLE_PATH))[0]["result"]["tools"]
        self.assertEqual(len(without), 9)
        self.assertEqual(sorted(set(t["name"] for t in with_path) - set(t["name"] for t in without)), ["find_people"])

    def test_missing_configuration_exits_with_status_1_and_a_message_on_stderr(self):
        for env, lang, message in (
                ({"MATTERMOST_URL": None}, None, "MATTERMOST_URL is missing"),
                ({"MATTERMOST_URL": None}, "es", "Falta MATTERMOST_URL"),
                ({"MATTERMOST_TOKEN": None}, None, "MATTERMOST_TOKEN is missing"),
                ({"MATTERMOST_TOKEN": None}, "es", "Falta MATTERMOST_TOKEN")):
            done = self.run_server(MCP_LANG=lang, **env)
            self.assertEqual((done.returncode, done.stdout, done.stderr.strip()), (1, "", message))

    def test_http_mode_without_public_url_exits_with_a_message(self):
        done = self.run_server("--http")
        self.assertEqual((done.returncode, done.stderr.strip()),
                         (1, "In http mode set MCP_PUBLIC_URL (e.g. https://chat.example.com/mcp)"))

    def test_help_is_english_and_documents_every_environment_variable(self):
        done = self.run_server("--help", MCP_LANG="es")
        self.assertEqual(done.returncode, 0)
        for name in ("MATTERMOST_URL", "MATTERMOST_API_URL", "MATTERMOST_TOKEN", "MATTERMOST_TEAM",
                     "MATTERMOST_SIGNATURE", "MATTERMOST_READ_ONLY", "MATTERMOST_PEOPLE_PATH", "MCP_LANG",
                     "MCP_PUBLIC_URL", "MCP_RATE_LIMIT", "MCP_HOST", "MCP_PORT", "--http", "--host", "--port"):
            self.assertIn(name, done.stdout)
        self.assertIn("serve over public HTTP (multi-user, OAuth)", done.stdout)

    def test_the_server_needs_nothing_but_the_standard_library(self):
        # -S: no site-packages at all; -I: ignore the environment and the user site directory.
        done = subprocess.run([sys.executable, "-S", "-I", str(support.SERVER_PATH), "--help"],
                              capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_http_process_serves_health_landing_page_and_json_rpc(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, str(support.SERVER_PATH), "--http", "--port", str(port)],
            env=self.env(MATTERMOST_TOKEN=None, MCP_PUBLIC_URL=support.PUBLIC, MCP_LANG="es"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        base = "http://127.0.0.1:%d" % port

        def fetch(path, data=None, headers=None):
            request = urllib.request.Request(base + path, data=data, headers=headers or {})
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.read().decode()

        try:
            deadline = time.time() + 20
            while True:
                try:
                    health = json.loads(fetch("/health"))
                    break
                except OSError:
                    if proc.poll() is not None or time.time() > deadline:
                        raise
                    time.sleep(0.05)
            self.assertEqual(health, {"status": "ok", "version": "0.4.0"})
            self.assertIn("<h1>Conector MCP de Mattermost</h1>", fetch("/mcp", headers={"Accept": "text/html"}))
            answer = json.loads(fetch("/mcp", json.dumps(WHOAMI).encode(),
                                      {"Authorization": "Bearer " + support.TOKEN_ALICE,
                                       "Content-Type": "application/json"}))
            self.assertTrue(answer["result"]["content"][0]["text"].startswith("Actúo como @alice"))
        finally:
            proc.terminate()
            out, err = proc.communicate(timeout=20)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines()[0], "[mattermost-mcp] modo http en 127.0.0.1:%d  ->  público: "
                                              "https://chat.example.com/mcp  |  OAuth: https://chat.example.com" % port)


if __name__ == "__main__":
    unittest.main()
