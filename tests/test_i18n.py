"""Two languages: English by default, Spanish with MCP_LANG=es.

The Spanish side has a hard rule: it must say exactly what v0.3.0 said (v0.3.0 was Spanish
only and is what existing users see). tests/golden/ holds recordings of v0.3.0 answering a
long list of requests against the fake Mattermost of support.py; here the same requests are
replayed against the current code and compared byte for byte.
"""

import ast
import copy
import json
import re
import string
import unittest
from unittest import mock

import support
from support import server


def golden(name):
    with open(support.GOLDEN / name, encoding="utf-8") as fh:
        return json.load(fh)


def dump(value):
    """Order-sensitive, readable form: what gets compared against the recordings."""
    return json.dumps(value, ensure_ascii=False, indent=1)


def translate_calls():
    """Every _() call in the server source, as (line number, English text)."""
    tree = ast.parse(support.SERVER_PATH.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_":
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((node.lineno, arg.value))
            elif isinstance(arg, ast.Name) and isinstance(getattr(server, arg.id, None), str):
                found.append((node.lineno, getattr(server, arg.id)))      # a module constant
            else:
                found.append((node.lineno, None))
    return found


def placeholders(text):
    return sorted(name for _, name, _, _ in string.Formatter().parse(text) if name is not None)


# Spanish strings that cannot be compared with a recording of v0.3.0, with the reason.
# Each one is pinned below instead, in test_strings_without_a_recording_are_pinned.
NOT_IN_V030 = {
    # New in 0.4.0.
    "{name} is not a valid Mattermost id (26 lowercase letters or digits)":
        "{name} no es un id de Mattermost válido (26 letras minúsculas o dígitos)",
    "MATTERMOST_PEOPLE_PATH must be a path on the Mattermost server, starting with /":
        "MATTERMOST_PEOPLE_PATH debe ser una ruta del servidor de Mattermost que empiece por /",
    "Invalid params": "Parámetros inválidos",
    "Mattermost did not answer with JSON ({method} {path}). Check MATTERMOST_URL and MATTERMOST_API_URL.":
        "Mattermost no respondió con JSON ({method} {path}). Revisa MATTERMOST_URL y MATTERMOST_API_URL.",
    # Reworded in 0.4.0: v0.3.0 named a specific product, a private plugin or a private host here.
    "Company directory: finds people by name, job title, department or extension, who knows about a "
    "topic, who is absent today, or the members of a department. Returns job title, department, "
    "manager, phone numbers, @username and absences. Use it to work out who to write to.":
        "Directorio de la empresa: busca personas por nombre, puesto, departamento o extensión, "
        "quién sabe de un tema, quién está ausente hoy, o los miembros de un departamento. Devuelve "
        "puesto, departamento, responsable, teléfonos, @usuario y ausencias. Úsalo para saber a quién escribir.",
    "The directory is not available (plugin not installed or disabled)":
        "El directorio no está disponible (plugin sin instalar o desactivado)",
    "In http mode set MCP_PUBLIC_URL (e.g. https://chat.example.com/mcp)":
        "En modo http define MCP_PUBLIC_URL (p. ej. https://chat.example.com/mcp)",
    # Same as v0.3.0, but the text ends with an error message of the operating system.
    "Could not connect to Mattermost: {reason}": "No se pudo conectar con Mattermost: {reason}",
    # Same as v0.3.0, which answered this to params that were not an object. 0.4.0 answers
    # "Invalid params" there (see fixed_since_v030), so no recording reaches these two any more.
    "Internal error": "Error interno",
    "internal error:": "error interno:",
}


def fixed_since_v030(kind, session):
    """The recorded session with the answers that 0.4.0 changed on purpose, written by hand.

    Each one is a bug of v0.3.0 that needed a malformed request or an unusual configuration to
    show. The recordings stay as v0.3.0 wrote them: this is the only place where an expectation
    is rewritten, and every rewrite says why."""
    session = copy.deepcopy(session)

    if (kind, session["name"]) == ("stdio", "protocol"):
        for i, request in enumerate(session["input"]):
            step = session["steps"][i]
            if request == []:
                # JSON-RPC 2.0: an empty batch is an invalid request. v0.3.0 did not answer at all.
                assert step["output"] is None
                session["steps"][i] = {
                    "output": {"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32600, "message": "Petición inválida"}},
                    "canonical_json": True, "log": step["log"], "upstream": step["upstream"]}
            elif isinstance(request, dict) and isinstance(request.get("params"), list):
                # Params that are not an object are the client's mistake (-32602). v0.3.0 tripped
                # over them and answered "internal error", with a traceback line in the log.
                assert step["output"]["error"] == {"code": -32603, "message": "Error interno"}
                step["output"]["error"] = {"code": -32602, "message": "Parámetros inválidos"}
                step["log"] = []

    if (kind, session["name"]) == ("http", "public-url-without-path"):
        # MCP_PUBLIC_URL without a path: the endpoint is served at /mcp, but v0.3.0 announced the
        # bare origin as the server URL and as the OAuth resource, so a client that followed
        # either got a 404. 0.4.0 announces the URL it serves.
        bare, served = "https://mcp.example.com", "https://mcp.example.com/mcp"
        session["startup_log"] = [line.replace("público: %s  |" % bare, "público: %s  |" % served)
                                  for line in session["startup_log"]]
        for response in session["responses"]:
            body = None
            if "resource" in response.get("json", {}):
                assert response["json"]["resource"] == response["json"]["resource_documentation"] == bare
                response["json"].update(resource=served, resource_documentation=served)
                body = json.dumps(response["json"], ensure_ascii=False)
            elif "<pre>%s</pre>" % bare in response.get("text", ""):
                response["text"] = body = response["text"].replace("<pre>%s</pre>" % bare, "<pre>%s</pre>" % served)
            if body is not None:
                for header in response["headers"]:
                    if header[0] == "Content-Length":
                        header[1] = str(len(body.encode("utf-8")))
    return session


class TranslationTable(unittest.TestCase):
    def test_every_english_string_has_a_spanish_entry(self):
        calls = translate_calls()
        self.assertGreater(len(calls), 80)
        for line, text in calls:
            self.assertIsNotNone(text, "line %d: _() needs a string literal or a module constant" % line)
            self.assertIn(text, server.ES, "line %d: no Spanish entry" % line)

    def test_no_spanish_entry_is_left_unused(self):
        used = {text for _, text in translate_calls()}
        self.assertEqual(sorted(set(server.ES) - used), [])

    def test_translations_keep_the_same_placeholders(self):
        for english, spanish in server.ES.items():
            self.assertEqual(placeholders(english), placeholders(spanish), english)

    def test_no_spanish_entry_is_empty_or_identical_to_english(self):
        for english, spanish in server.ES.items():
            self.assertTrue(spanish.strip(), english)
            self.assertNotEqual(english, spanish)

    def test_landing_page_exists_in_both_languages_with_the_same_placeholders(self):
        self.assertEqual(sorted(server.LANDING), ["en", "es"])
        self.assertEqual(placeholders(server.LANDING["en"]), placeholders(server.LANDING["es"]))
        self.assertIn('<html lang="en">', server.LANDING["en"])
        self.assertIn('<html lang="es">', server.LANDING["es"])

    def test_english_is_the_default_language(self):
        self.assertEqual(server.pick_lang(None), "en")
        self.assertEqual(server.pick_lang(""), "en")
        self.assertEqual(server.pick_lang("en"), "en")

    def test_mcp_lang_es_selects_spanish(self):
        self.assertEqual(server.pick_lang("es"), "es")
        self.assertEqual(server.pick_lang(" ES "), "es")

    def test_unknown_mcp_lang_falls_back_to_english(self):
        for value in ("fr", "es_ES", "español", "1", "en-GB"):
            self.assertEqual(server.pick_lang(value), "en", value)

    def test_lookup_returns_english_unless_spanish_is_selected(self):
        with mock.patch.object(server, "LANG", "en"):
            self.assertEqual(server._("Missing channel"), "Missing channel")
        with mock.patch.object(server, "LANG", "es"):
            self.assertEqual(server._("Missing channel"), "Falta el canal")
            self.assertEqual(server._("not in the table"), "not in the table")


class SpanishMatchesV030(support.ServerCase):
    """MCP_LANG=es: users of the Spanish deployment must see no change from v0.3.0."""

    LANG = "es"

    def test_tool_definitions_match_v030_except_the_find_people_description(self):
        recorded = golden("v030_static.json")
        for key, local_files in (("tool_defs_local", True), ("tool_defs_remote", False)):
            now = support.mask_allowed_differences(server.tool_defs(local_files))
            self.assertEqual(dump(now), dump(recorded[key]), key)

    def test_find_people_description_is_the_v030_one_without_the_product_name(self):
        described = {t["name"]: t["description"] for t in server.tool_defs(True)}
        self.assertEqual(
            described["find_people"],
            "Directorio de la empresa: busca personas por nombre, puesto, departamento o extensión, "
            "quién sabe de un tema, quién está ausente hoy, o los miembros de un departamento. Devuelve "
            "puesto, departamento, responsable, teléfonos, @usuario y ausencias. Úsalo para saber a quién escribir.")

    def test_instructions_match_v030(self):
        result = self.rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(result["instructions"], golden("v030_static.json")["instructions"])

    def test_landing_page_matches_v030(self):
        self.assertEqual(server.LANDING["es"], golden("v030_static.json")["landing"])

    def test_stdio_sessions_match_v030(self):
        for session in golden("v030_stdio.json"):
            now = support.mask_allowed_differences(support.play_stdio(server, self.fake, session))
            session = fixed_since_v030("stdio", session)
            with self.subTest(session=session["name"]):
                self.assertEqual(now["exit"], session["exit"])
                self.assertEqual(now["startup_log"], session["startup_log"])
                self.assertEqual(len(now["steps"]), len(session["steps"]))
                for i, (request, got, want) in enumerate(zip(session["input"], now["steps"], session["steps"])):
                    self.assertEqual(dump(got), dump(want), "step %d: %s" % (i, json.dumps(request)[:300]))

    def test_http_sessions_match_v030(self):
        for session in golden("v030_http.json"):
            now = support.mask_allowed_differences(support.play_http(server, self.fake, session))
            session = fixed_since_v030("http", session)
            with self.subTest(session=session["name"]):
                self.assertEqual(now["startup_log"], session["startup_log"])
                self.assertEqual(len(now["exchanges"]), len(session["responses"]))
                for i, (request, got, want) in enumerate(zip(session["exchanges"], now["exchanges"],
                                                             session["responses"])):
                    self.assertEqual(dump(got), dump(want), "exchange %d: %s" % (i, json.dumps(request)[:300]))

    def test_every_spanish_string_is_checked_against_v030_or_pinned(self):
        """Replays all the recordings and notes which translations were used on the way:
        every entry of the table must either show up there or be in NOT_IN_V030."""
        seen = set()
        lookup = server._

        def spy(text):
            seen.add(text)
            return lookup(text)

        with mock.patch.object(server, "_", spy):
            server.tool_defs(True), server.tool_defs(False)
            for session in golden("v030_stdio.json"):
                support.play_stdio(server, self.fake, session)
            for session in golden("v030_http.json"):
                support.play_http(server, self.fake, session)
        never_compared = set(server.ES) - seen
        self.assertEqual(sorted(never_compared - set(NOT_IN_V030)), [],
                         "Spanish strings that no recording of v0.3.0 exercises")
        self.assertEqual(sorted(set(NOT_IN_V030) - set(server.ES)), [], "stale entries in NOT_IN_V030")

    def test_the_rewritten_expectations_are_exactly_the_known_ones(self):
        # fixed_since_v030 must not grow into a way of hiding differences: count what it touches.
        changed = []
        for kind, name, parts in (("stdio", "v030_stdio.json", "steps"), ("http", "v030_http.json", "responses")):
            for session in golden(name):
                fixed = fixed_since_v030(kind, session)
                changed += [(kind, session["name"], i) for i, (a, b) in enumerate(zip(session[parts], fixed[parts]))
                            if a != b]
                if session["startup_log"] != fixed["startup_log"]:
                    changed.append((kind, session["name"], "startup_log"))
                self.assertEqual({k: v for k, v in fixed.items() if k not in (parts, "startup_log")},
                                 {k: v for k, v in session.items() if k not in (parts, "startup_log")})
        self.assertEqual(changed, [("stdio", "protocol", 16), ("stdio", "protocol", 17),
                                   ("http", "public-url-without-path", 0),
                                   ("http", "public-url-without-path", 1),
                                   ("http", "public-url-without-path", 2),
                                   ("http", "public-url-without-path", "startup_log")])

    def test_strings_without_a_recording_are_pinned(self):
        for english, spanish in NOT_IN_V030.items():
            self.assertEqual(server.ES[english], spanish)

    def test_recordings_mask_only_what_differs_by_design(self):
        # Version, find_people description and the Content-Length that depends on it: nothing else.
        text = "".join((support.GOLDEN / name).read_text(encoding="utf-8")
                       for name in ("v030_static.json", "v030_stdio.json", "v030_http.json"))
        for marker in (support.FIND_PEOPLE_MARKER, support.VERSION_MARKER, support.LENGTH_MARKER):
            self.assertIn(marker, text)
        placeholders_in_requests = {"<<fake>>", "<<people-path>>", "<<golden>>", "<<raw>>", "<<session-id>>",
                                    "<<zeros-base64:20971520>>", "<<zeros-base64:20971521>>"}
        found = set(re.findall(r"<<[^<>]*>>", text))
        self.assertEqual(found - placeholders_in_requests,
                         {support.FIND_PEOPLE_MARKER, support.VERSION_MARKER, support.LENGTH_MARKER})


class EnglishHasNoSpanishLeftovers(support.ServerCase):
    """MCP_LANG=en (the default): the same sessions must not answer with any Spanish string."""

    LANG = "en"

    def spanish_strings(self):
        # Short labels ("tel", "grupo") would match by accident inside other text: check the sentences.
        return [s for s in server.ES.values() if len(s) >= 12 and "{" not in s]

    def assert_english(self, text, where):
        for spanish in self.spanish_strings():
            self.assertNotIn(spanish, text, where)

    def test_stdio_sessions_answer_in_english(self):
        for session in golden("v030_stdio.json"):
            now = support.play_stdio(server, self.fake, copy.deepcopy(session))
            self.assert_english(dump([now["exit"], now["startup_log"], now["steps"]]), session["name"])

    def test_http_sessions_answer_in_english(self):
        for session in golden("v030_http.json"):
            now = support.play_http(server, self.fake, copy.deepcopy(session))
            self.assert_english(dump([now["startup_log"], now["exchanges"]]), session["name"])

    def test_tool_definitions_and_instructions_are_english(self):
        text = dump([server.tool_defs(True), server.tool_defs(False), server._(server.INSTRUCTIONS)])
        self.assert_english(text, "tool definitions")
        self.assertIn("ON BEHALF OF THE authenticated USER", text)
        self.assertIn("Mattermost connector.", text)

    def test_source_has_no_spanish_outside_the_translation_data(self):
        """Comments, docstrings and --help are English only: accented letters may appear
        only in the ES table and in the Spanish landing page."""
        tree = ast.parse(support.SERVER_PATH.read_text(encoding="utf-8"))
        allowed = set(server.ES.values()) | {server.LANDING["es"]}
        accents = set("áéíóúñ¿¡ÁÉÍÓÚÑ")
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and accents & set(node.value):
                self.assertIn(node.value, allowed, "line %d" % node.lineno)
        for number, line in enumerate(support.SERVER_PATH.read_text(encoding="utf-8").splitlines(), 1):
            if "#" in line and accents & set(line.split("#", 1)[1]) and '"' not in line:
                self.fail("Spanish comment on line %d: %s" % (number, line))


if __name__ == "__main__":
    unittest.main()
