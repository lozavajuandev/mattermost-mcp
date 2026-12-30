"""Shared test support: the server module, a fake Mattermost API and drivers for both modes.

Nothing here touches the network beyond 127.0.0.1, and nothing needs a real Mattermost.

The golden transcripts in tests/golden/ were recorded against the seed data below.
Add to it freely, but do not change what is already there: the recordings depend on it.
"""

import base64
import contextlib
import hashlib
import http.client
import importlib.util
import json
import os
import re
import socket
import sys
import threading
import time
import unittest
import urllib.parse
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SERVER_PATH = ROOT / "mattermost_mcp.py"
GOLDEN = Path(__file__).resolve().parent / "golden"

# The tests only talk to 127.0.0.1: make urllib ignore any proxy configured on this machine.
os.environ["no_proxy"] = "*"


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = load_module(SERVER_PATH, "mattermost_mcp")

SITE = "https://chat.example.com"            # public Mattermost URL used in every test
PUBLIC = "https://chat.example.com/mcp"      # public URL of the MCP endpoint in HTTP mode
PEOPLE_PATH = "/plugins/com.example.directory/api/v1/people"


def stop_quickly(httpd, thread):
    """shutdown() only takes effect when serve_forever() wakes up (every 0.5 s): poke it awake."""
    stopper = threading.Thread(target=httpd.shutdown, daemon=True)
    stopper.start()
    time.sleep(0.01)
    try:
        socket.create_connection(httpd.server_address[:2], timeout=1).close()
    except OSError:
        pass
    stopper.join(5)
    httpd.server_close()
    thread.join(5)


# --------------------------------------------------------------------------- #
# Seed data of the fake Mattermost
# --------------------------------------------------------------------------- #
def mmid(label, n=0):
    """A deterministic 26-character id in the Mattermost alphabet."""
    return (label + "0" * 22)[:22] + "%04d" % n


def token_for(username):
    return ("token" + username + "0" * 26)[:26]


def _user(username, first, last, position="", delete_at=0):
    return {"id": mmid(username), "username": username, "first_name": first, "last_name": last,
            "position": position, "delete_at": delete_at}


T0 = 1767268800000                           # 2026-01-01 12:00 UTC, in milliseconds

USERS = [
    _user("alice", "Alice", "Example", "Engineer"),
    _user("bob", "Bob", "Example"),
    _user("carol", "Carol", "Example", "Designer"),           # member of two teams
    _user("dave", "Dave", "Example", "Retired", delete_at=T0),  # deactivated
    _user("erin", "", ""),                                     # member of no team
    _user("frank", "Frank", "Example"),                        # token only good for /users/me
]
ALICE, BOB, CAROL, DAVE, ERIN, FRANK = (u["id"] for u in USERS)
TOKEN_ALICE, TOKEN_BOB, TOKEN_CAROL, TOKEN_DAVE, TOKEN_ERIN, TOKEN_FRANK = (token_for(u["username"]) for u in USERS)
TOKEN_BROKEN = token_for("broken")           # Mattermost answers 500 to this one
TOKEN_UNKNOWN = token_for("unknown")         # Mattermost answers 401 to this one

TEAM_MAIN = {"id": mmid("teammain"), "name": "main", "display_name": "Main Team"}
TEAM_SECOND = {"id": mmid("teamsecond"), "name": "second", "display_name": "Second Team"}
TEAMS_OF = {ALICE: [TEAM_MAIN], BOB: [TEAM_MAIN], CAROL: [TEAM_MAIN, TEAM_SECOND],
            DAVE: [TEAM_MAIN], ERIN: [], FRANK: [TEAM_MAIN]}


def _channel(label, name, display, kind, team, members):
    return {"id": mmid(label), "name": name, "display_name": display, "type": kind,
            "team_id": team["id"] if team else "", "members": members}


CHANNELS = [
    _channel("chantown", "town-square", "Town Square", "O", TEAM_MAIN, [ALICE, BOB, CAROL, DAVE, FRANK]),
    _channel("chanempty", "empty-room", "Empty Room", "O", TEAM_MAIN, [ALICE]),
    _channel("chansecret", "secret-plans", "Secret Plans", "P", TEAM_MAIN, [ALICE, BOB]),
    # A channel whose *name* looks like an id (26 lowercase letters).
    _channel("chanidlike", "abcdefghijklmnopqrstuvwxyz", "Id Lookalike", "O", TEAM_MAIN, [ALICE]),
    _channel("chansecondchat", "second-chat", "Second Chat", "O", TEAM_SECOND, [CAROL]),
    _channel("chansecondtown", "town-square", "Town Square", "O", TEAM_SECOND, [CAROL]),
    _channel("dmalicebob", ALICE + "__" + BOB, "", "D", None, [ALICE, BOB]),
    _channel("gmalicebobcarol", hashlib.sha1("".join(sorted([ALICE, BOB, CAROL])).encode()).hexdigest(),
             "alice, bob, carol", "G", None, [ALICE, BOB, CAROL]),
]
TOWN, EMPTY, SECRET, IDLIKE, SECOND_CHAT, SECOND_TOWN, DM_ALICE_BOB, GROUP_ABC = (c["id"] for c in CHANNELS)


def _post(n, channel, user, message, root="", files=None):
    p = {"id": mmid("post", n), "create_at": T0 + n * 60000, "update_at": T0 + n * 60000, "user_id": user,
         "channel_id": channel, "root_id": mmid("post", root) if root else "", "message": message}
    if files:
        p["file_ids"] = [mmid("seedfile", i) for i in range(1, files + 1)]
    return p


POSTS = [
    _post(1, TOWN, ALICE, "Hello team"),
    _post(2, TOWN, BOB, "Reply in the thread", root=1),
    _post(3, TOWN, BOB, "Report attached", files=2),
    _post(4, TOWN, CAROL, "Standalone note with ñ and 🎉"),
    _post(5, TOWN, ALICE, "Second reply", root=1),
    _post(6, SECRET, BOB, "The secret plan"),
    _post(7, DM_ALICE_BOB, BOB, "Hi Alice"),
    _post(8, GROUP_ABC, CAROL, "Hello group"),
    _post(9, SECOND_CHAT, CAROL, "Hello second team"),
]


def post_id(n):
    return mmid("post", n)


PEOPLE = [
    {"name": "Alice Example", "mm_username": "alice", "job_title": "Engineer", "department": "Engineering",
     "manager": "Carol Example", "manager_username": "carol", "work_phone": "101", "mobile": "555-0100",
     "email": "mailbox-of-alice", "location": "Head office", "absent_until": "2026-01-15", "absent": True,
     "skills": ["python", "mattermost"]},
    {"name": "Bob Example", "mm_username": "bob", "job_title": "Accountant", "department": "Finance",
     "manager": "Dana Example", "work_phone": "102", "absent": True, "skills": []},
    {"name": "Carol Example", "department": "Engineering", "skills": ["design"]},
    {"name": "Dana Example"},
]


# --------------------------------------------------------------------------- #
# Fake Mattermost API (v4) + optional company directory endpoint
# --------------------------------------------------------------------------- #
class FakeMattermost:
    """A tiny in-memory Mattermost on 127.0.0.1 that records every request it gets."""

    def __init__(self, people_path=PEOPLE_PATH):
        self.people_path = people_path
        self.lock = threading.Lock()
        self.reset()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *a):
                pass

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                with fake.lock:
                    code, obj = fake.handle(self.command, self.path, self.headers, body)
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        stop_quickly(self.httpd, self.thread)

    def reset(self):
        self.users = {u["id"]: dict(u) for u in USERS}
        self.tokens = {token_for(u["username"]): u["id"] for u in USERS}
        self.channels = {c["id"]: dict(c) for c in CHANNELS}
        self.posts = {p["id"]: dict(p) for p in POSTS}
        self.files = {}          # file id -> {"filename", "content", "channel_id", "content_type"}
        self.reactions = []
        self.requests = []       # every request received, in order
        self.seq = 0

    # -- helpers ------------------------------------------------------------
    def _next(self, label):
        self.seq += 1
        return mmid(label, self.seq)

    @staticmethod
    def _public(channel):
        return {k: v for k, v in channel.items() if k != "members"}

    def _post_list(self, posts):
        """A Mattermost PostList: newest first."""
        posts = sorted(posts, key=lambda p: p["create_at"], reverse=True)
        return {"order": [p["id"] for p in posts], "posts": {p["id"]: p for p in posts}}

    def upstream(self, start=0):
        """Compact view of the requests received since `start`: ["METHOD path", body]."""
        out = []
        for r in self.requests[start:]:
            path = r["path"]
            if self.people_path:
                path = path.replace(self.people_path, "<<people-path>>")
            body = r["json"] if r["multipart"] is None else {"multipart": r["multipart"]}
            if path == "/api/v4/users/ids" and isinstance(body, list):
                body = sorted(body)          # the server builds this list from a set
            out.append([r["method"] + " " + path, body])
        return out

    # -- request handling ---------------------------------------------------
    ROUTES = [
        ("GET", r"/users/me", "r_me"),
        ("GET", r"/users/me/teams", "r_my_teams"),
        ("GET", r"/users/me/teams/([^/]+)/channels", "r_my_channels"),
        ("GET", r"/users/username/([^/]+)", "r_user_by_name"),
        ("POST", r"/users/ids", "r_users_by_ids"),
        ("POST", r"/users/search", "r_users_search"),
        ("GET", r"/teams/([^/]+)", "r_team"),
        ("GET", r"/teams/([^/]+)/channels/name/([^/]+)", "r_channel_by_name"),
        ("POST", r"/teams/([^/]+)/posts/search", "r_search_posts"),
        ("POST", r"/channels/direct", "r_direct"),
        ("POST", r"/channels/group", "r_group"),
        ("GET", r"/channels/([^/]+)", "r_channel"),
        ("GET", r"/channels/([^/]+)/posts", "r_channel_posts"),
        ("POST", r"/posts", "r_create_post"),
        ("GET", r"/posts/([^/]+)", "r_post"),
        ("GET", r"/posts/([^/]+)/thread", "r_thread"),
        ("PUT", r"/posts/([^/]+)/patch", "r_patch_post"),
        ("POST", r"/files", "r_upload"),
        ("POST", r"/reactions", "r_reaction"),
    ]

    def handle(self, method, raw_path, headers, body):
        path, _, query = raw_path.partition("?")
        ctype = headers.get("Content-Type", "")
        record = {"method": method, "path": raw_path, "headers": dict(headers.items()), "body": body,
                  "json": None, "multipart": None}
        if ctype.startswith("application/json") and body:
            record["json"] = json.loads(body.decode())
        elif ctype.startswith("multipart/form-data"):
            record["multipart"] = self._multipart_summary(ctype, body)
        self.requests.append(record)

        auth = headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        if token == TOKEN_BROKEN:
            return 500, {"message": "The database is down"}
        me = self.tokens.get(token)
        if me is None:
            return 401, {"message": "Invalid or expired session, please login again."}
        self.me = me
        self.query = dict(urllib.parse.parse_qsl(query))
        if self.people_path and path == self.people_path and method == "GET":
            return self.r_people()
        if token == TOKEN_FRANK and path != "/api/v4/users/me":
            return 401, {"message": "Invalid or expired session, please login again."}
        for verb, pattern, name in self.ROUTES:
            m = re.fullmatch("/api/v4" + pattern, path)
            if verb == method and m:
                args = [urllib.parse.unquote(g) for g in m.groups()]
                return getattr(self, name)(record["json"], *args)
        return 404, {"message": "Sorry, we could not find the page."}

    def _multipart_summary(self, ctype, body):
        boundary = re.search(r"boundary=([^;]+)", ctype).group(1).encode()
        out = {}
        for chunk in body.split(b"--" + boundary)[1:-1]:
            head, _, content = chunk[2:-2].partition(b"\r\n\r\n")
            head = head.decode()
            name = re.search(r'\bname="([^"]*)"', head).group(1)
            if name == "channel_id":
                out["channel_id"] = content.decode()
            else:
                out["field"] = name
                out["filename"] = re.search(r'filename="([^"]*)"', head).group(1)
                out["content_type"] = re.search(r"Content-Type: (.*)", head).group(1).strip()
                out["size"] = len(content)
                out["sha256"] = hashlib.sha256(content).hexdigest()
                self._last_upload = content
        return out

    # -- users, teams -------------------------------------------------------
    def r_me(self, body):
        return 200, self.users[self.me]

    def r_my_teams(self, body):
        return 200, TEAMS_OF[self.me]

    def r_user_by_name(self, body, username):
        for u in self.users.values():
            if u["username"] == username:
                return 200, u
        return 404, {"message": "User not found"}

    def r_users_by_ids(self, body):
        return 200, [self.users[i] for i in body if i in self.users]

    def r_users_search(self, body):
        term = body["term"].lower()
        return 200, [u for u in self.users.values()
                     if term in (u["username"] + " " + u["first_name"] + " " + u["last_name"]).lower()][:body["limit"]]

    def r_team(self, body, team_id):
        for t in (TEAM_MAIN, TEAM_SECOND):
            if t["id"] == team_id:
                return 200, t
        return 404, {"message": "Team not found"}

    # -- channels -----------------------------------------------------------
    def r_my_channels(self, body, team_id):
        return 200, [self._public(c) for c in self.channels.values()
                     if self.me in c["members"] and c["team_id"] in (team_id, "")]

    def r_channel_by_name(self, body, team_id, name):
        for c in self.channels.values():
            if c["team_id"] == team_id and c["name"] == name and self.me in c["members"]:
                return 200, self._public(c)
        return 404, {"message": "Channel not found"}

    def r_channel(self, body, channel_id):
        c = self.channels.get(channel_id)
        if not c or self.me not in c["members"]:
            return 404, {"message": "Channel not found"}
        return 200, self._public(c)

    def r_direct(self, body):
        a, b = sorted(body)
        for c in self.channels.values():
            if c["type"] == "D" and sorted(set(c["members"])) == sorted({a, b}):
                return 200, self._public(c)
        c = {"id": self._next("newdm"), "name": a + "__" + b, "display_name": "", "type": "D",
             "team_id": "", "members": sorted({a, b})}
        self.channels[c["id"]] = c
        return 201, self._public(c)

    def r_group(self, body):
        members = sorted(set(body) | {self.me})
        if len(members) < 3:
            return 400, {"message": "Group channels need at least 3 members"}
        for c in self.channels.values():
            if c["type"] == "G" and sorted(c["members"]) == members:
                return 200, self._public(c)
        c = {"id": self._next("newgm"), "name": hashlib.sha1("".join(members).encode()).hexdigest(),
             "display_name": ", ".join(sorted(self.users[i]["username"] for i in members)), "type": "G",
             "team_id": "", "members": members}
        self.channels[c["id"]] = c
        return 201, self._public(c)

    # -- posts --------------------------------------------------------------
    def r_channel_posts(self, body, channel_id):
        c = self.channels.get(channel_id)
        if not c or self.me not in c["members"]:
            return 403, {"message": "You do not have the appropriate permissions."}
        posts = sorted((p for p in self.posts.values() if p["channel_id"] == channel_id),
                       key=lambda p: p["create_at"], reverse=True)
        return 200, self._post_list(posts[:int(self.query.get("per_page", 60))])

    def _readable_post(self, post_id_):
        p = self.posts.get(post_id_)
        if p and self.me in self.channels[p["channel_id"]]["members"]:
            return p
        return None

    def r_post(self, body, post_id_):
        p = self._readable_post(post_id_)
        return (200, p) if p else (404, {"message": "Post not found"})

    def r_thread(self, body, post_id_):
        p = self._readable_post(post_id_)
        if not p:
            return 404, {"message": "Post not found"}
        root = p["root_id"] or p["id"]
        return 200, self._post_list([q for q in self.posts.values() if root in (q["id"], q["root_id"])])

    def r_search_posts(self, body, team_id):
        terms = body["terms"].lower()
        hits = [p for p in self.posts.values()
                if terms in p["message"].lower()
                and self.me in self.channels[p["channel_id"]]["members"]
                and self.channels[p["channel_id"]]["team_id"] in (team_id, "")]
        return 200, self._post_list(hits)

    def r_create_post(self, body):
        c = self.channels.get(body["channel_id"])
        if not c or self.me not in c["members"]:
            return 403, {"message": "You do not have the appropriate permissions."}
        now = T0 + 3600000 + self.seq * 60000
        p = {"id": self._next("newpost"), "create_at": now, "update_at": now, "user_id": self.me,
             "channel_id": c["id"], "root_id": body.get("root_id", ""), "message": body["message"]}
        if body.get("file_ids"):
            p["file_ids"] = body["file_ids"]
        self.posts[p["id"]] = p
        return 201, p

    def r_patch_post(self, body, post_id_):
        p = self._readable_post(post_id_)
        if not p:
            return 404, {"message": "Post not found"}
        if p["user_id"] != self.me:
            return 403, {"message": "You do not have the appropriate permissions."}
        p["message"] = body["message"]
        return 200, p

    def r_upload(self, body):
        summary = self.requests[-1]["multipart"]
        fid = self._next("newfile")
        self.files[fid] = {"filename": summary["filename"], "content": self._last_upload,
                           "channel_id": summary["channel_id"], "content_type": summary["content_type"]}
        return 201, {"file_infos": [{"id": fid, "name": summary["filename"]}], "client_ids": []}

    def r_reaction(self, body):
        if not self._readable_post(body["post_id"]):
            return 404, {"message": "Post not found"}
        self.reactions.append(body)
        return 201, dict(body, create_at=T0)

    # -- company directory --------------------------------------------------
    def r_people(self):
        q = self.query
        if q.get("q") == "boom":
            return 500, {"message": "The directory backend is down"}
        if "skill" in q:
            hits = [p for p in PEOPLE if q["skill"].lower() in p.get("skills", [])]
        elif "department" in q:
            hits = [p for p in PEOPLE if p.get("department", "").lower() == q["department"].lower()]
        elif q.get("absent") == "1":
            hits = [p for p in PEOPLE if p.get("absent")]
        else:
            needle = q.get("q", "").lower()
            hits = [p for p in PEOPLE if needle in " ".join(
                [p["name"], p.get("job_title", ""), p.get("department", "")]).lower()]
        return 200, {"people": hits[:int(q.get("limit", 15))], "total": len(hits)}


# --------------------------------------------------------------------------- #
# Drivers: run the server in-process, exactly as `python3 mattermost_mcp.py` would
# --------------------------------------------------------------------------- #
def _full_env(env):
    return dict({"no_proxy": "*"}, **{k: v for k, v in env.items() if v is not None})


def _joined(args):
    return " ".join(str(a) for a in args)


class _Feeder:
    """Stands in for sys.stdin: hands over one line at a time and notes where each one starts."""

    def __init__(self, lines, mark):
        self.lines, self.mark = lines, mark

    def __iter__(self):
        for i, line in enumerate(self.lines):
            self.mark(i)
            yield line + "\n"
        self.mark(len(self.lines))


class _Stdout:
    def __init__(self):
        self.lines = []

    def write(self, text):
        self.lines.extend(text.splitlines())

    def flush(self):
        pass


def run_main(mod, env, argv=(), lines=(), fake=None):
    """Runs main() to completion (stdio mode, or an early exit).

    Returns a dict: `exit` (None, or what was passed to sys.exit), `startup_log`,
    and one entry in `steps` per input line: {"raw", "log", "upstream"} where
    `raw` is the line written to stdout (None if the server stayed silent)."""
    logs, out, marks = [], _Stdout(), []

    def mark(i):
        marks.append((len(out.lines), len(logs), len(fake.requests) if fake else 0))

    result = {"exit": None}
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.dict(os.environ, _full_env(env), clear=True))
        stack.enter_context(mock.patch.object(sys, "argv", ["mattermost_mcp.py", *argv]))
        stack.enter_context(mock.patch.object(sys, "stdin", _Feeder(list(lines), mark)))
        stack.enter_context(mock.patch.object(sys, "stdout", out))
        stack.enter_context(mock.patch.object(mod, "log", lambda *a: logs.append(_joined(a))))
        try:
            mod.main()
        except SystemExit as e:
            result["exit"] = e.code
    result["startup_log"] = logs[:marks[0][1]] if marks else logs
    result["steps"] = []
    for (o0, l0, u0), (o1, l1, u1) in zip(marks, marks[1:]):
        written = out.lines[o0:o1]
        assert len(written) <= 1, "more than one output line for one input line: %r" % written
        result["steps"].append({"raw": written[0] if written else None, "log": logs[l0:l1],
                                "upstream": fake.upstream(u0)[:u1 - u0] if fake else []})
    return result


class Response:
    def __init__(self, status, headers, body):
        self.status, self.header_list, self.body = status, headers, body
        self.headers = {k.lower(): v for k, v in headers}

    def json(self):
        return json.loads(self.body.decode())


class HttpServer:
    """The HTTP mode, started through main() on an ephemeral port of 127.0.0.1."""

    def __init__(self, mod, env, argv=("--http", "--host", "127.0.0.1", "--port", "0")):
        self.mod, self.logs = mod, []
        captured, failure = [], []

        class Capturing(ThreadingHTTPServer):      # main() never returns the server: catch it as it is built
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                captured.append(self)

        def target():
            try:
                mod.main()
            except BaseException as e:             # noqa: also SystemExit
                failure.append(e)

        self._log_patch = mock.patch.object(mod, "log", lambda *a: self.logs.append(_joined(a)))
        self._log_patch.start()
        self.thread = threading.Thread(target=target, daemon=True)
        with mock.patch.dict(os.environ, _full_env(env), clear=True), \
                mock.patch.object(sys, "argv", ["mattermost_mcp.py", *argv]), \
                mock.patch.object(mod, "ThreadingHTTPServer", Capturing):
            self.thread.start()
            deadline = time.time() + 10
            while not failure and not (captured and self.logs) and time.time() < deadline:
                time.sleep(0.005)
        if failure or not captured:
            self._log_patch.stop()
            raise failure[0] if failure else RuntimeError("the HTTP server did not start")
        self.httpd = captured[0]
        self.port = self.httpd.server_address[1]

    def close(self):
        stop_quickly(self.httpd, self.thread)
        self._log_patch.stop()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def request(self, method, path, headers=None, body=None):
        """One request on its own connection. `body` may be None, bytes or str."""
        headers = dict(headers or {})
        if isinstance(body, str):
            body = body.encode()
        if body is not None and "Content-Length" not in headers:
            headers["Content-Length"] = str(len(body))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.putrequest(method, path, skip_accept_encoding=True)
            for k, v in headers.items():
                conn.putheader(k, v)
            conn.endheaders(body)
            r = conn.getresponse()
            return Response(r.status, r.getheaders(), r.read())
        finally:
            conn.close()

    def rpc(self, payload, token=TOKEN_ALICE, headers=None):
        """POSTs a JSON-RPC payload to the MCP endpoint with a bearer token."""
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        h.update(headers or {})
        return self.request("POST", "/mcp", h, json.dumps(payload))


# --------------------------------------------------------------------------- #
# Transcripts: replayable sessions, used for the golden recordings of v0.3.0
# --------------------------------------------------------------------------- #
def expand(value, fake):
    """Replaces the placeholders used in transcripts by this run's values."""
    if isinstance(value, str):
        m = re.fullmatch(r"<<zeros-base64:(\d+)>>", value)
        if m:
            return base64.b64encode(bytes(int(m.group(1)))).decode()
        return (value.replace("<<fake>>", fake.url).replace("<<people-path>>", fake.people_path or "")
                .replace("<<golden>>", str(GOLDEN)))
    if isinstance(value, list):
        return [expand(v, fake) for v in value]
    if isinstance(value, dict):
        return {k: expand(v, fake) for k, v in value.items()}
    return value


def _canonical(raw):
    """True if `raw` is exactly what json.dumps(obj, ensure_ascii=False) writes."""
    return json.dumps(json.loads(raw), ensure_ascii=False) == raw


def play_stdio(mod, fake, session):
    """Replays one stdio session {"env", "input": [...]} and returns what the server did.

    Each input is a JSON value, or {"<<raw>>": "text"} for a line that is not JSON."""
    fake.reset()
    lines = [i["<<raw>>"] if isinstance(i, dict) and "<<raw>>" in i else json.dumps(expand(i, fake))
             for i in session["input"]]
    run = run_main(mod, expand(session["env"], fake), lines=lines, fake=fake)
    steps = []
    for s in run["steps"]:
        step = {"output": None if s["raw"] is None else json.loads(s["raw"])}
        if s["raw"] is not None:
            step["canonical_json"] = _canonical(s["raw"])
        step["log"], step["upstream"] = s["log"], s["upstream"]
        steps.append(step)
    return {"exit": run["exit"], "startup_log": run["startup_log"], "steps": steps}


def play_http(mod, fake, session):
    """Replays one HTTP session {"env", "exchanges": [{"method", "path", "headers", "json"|"text", "repeat"}]}."""
    fake.reset()
    out = {"exchanges": []}
    with HttpServer(mod, expand(session["env"], fake)) as srv:
        out["startup_log"] = list(srv.logs)
        for ex in session["exchanges"]:
            headers = dict(ex.get("headers") or {})
            body = ex.get("text")
            if "json" in ex:
                body = json.dumps(expand(ex["json"], fake))
                headers.setdefault("Content-Type", "application/json")
            for _ in range(ex.get("repeat", 1)):
                l0, u0 = len(srv.logs), len(fake.requests)
                r = srv.request(ex["method"], ex["path"], headers, body)
            got = {"status": r.status, "headers": [
                [k, "<<session-id>>" if k.lower() == "mcp-session-id" else v.strip()]
                for k, v in r.header_list if k.lower() != "date"]}
            text = r.body.decode()
            if r.headers.get("content-type", "").startswith("application/json"):
                got["json"], got["canonical_json"] = json.loads(text), _canonical(text)
            else:
                got["text"] = text
            got["log"], got["upstream"] = srv.logs[l0:], fake.upstream(u0)
            out["exchanges"].append(got)
    return out


FIND_PEOPLE_MARKER = "<<find_people description: reworded in 0.4.0>>"
VERSION_MARKER = "<<version>>"
LENGTH_MARKER = "<<length: depends on the find_people description>>"


def mask_allowed_differences(value):
    """Masks, in place, the two things that differ from v0.3.0 by design: the description of
    find_people (and so the Content-Length of the HTTP responses carrying it) and the server version."""
    if isinstance(value, list):
        for v in value:
            mask_allowed_differences(v)
    elif isinstance(value, dict):
        if value.get("name") == "find_people" and "description" in value:
            value["description"] = FIND_PEOPLE_MARKER
        if set(value) == {"name", "version"} or set(value) == {"status", "version"}:
            value["version"] = VERSION_MARKER
        for v in value.values():
            mask_allowed_differences(v)
        if "headers" in value and FIND_PEOPLE_MARKER in json.dumps(value.get("json")):
            for header in value["headers"]:
                if header[0].lower() == "content-length":
                    header[1] = LENGTH_MARKER
    return value


# --------------------------------------------------------------------------- #
# Base class for the tests
# --------------------------------------------------------------------------- #
class ServerCase(unittest.TestCase):
    """A fake Mattermost shared by the class, reset before every test; language pinned per class."""

    LANG = "en"
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeMattermost()
        cls.addClassCleanup(cls.fake.stop)

    def setUp(self):
        self.fake.reset()
        # The server reads urllib's HTTPError but leaves closing it to the garbage collector, as
        # v0.3.0 did; newer Pythons report that. Known, harmless, and not what these tests are about.
        warnings.filterwarnings("ignore", message="Implicitly cleaning up", category=ResourceWarning)
        patcher = mock.patch.object(server, "LANG", self.LANG)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = []
        log_patch = mock.patch.object(server, "log", lambda *a: self.logs.append(_joined(a)))
        log_patch.start()
        self.addCleanup(log_patch.stop)

    # -- stdio / in-process helpers ----------------------------------------
    def env(self, **extra):
        env = {"MATTERMOST_URL": SITE, "MATTERMOST_API_URL": self.fake.url, "MATTERMOST_TOKEN": TOKEN_ALICE}
        env.update(extra)
        return env

    def tools(self, token=TOKEN_ALICE, team=None, **kw):
        mm = server.Mattermost(SITE, token, team, api_url=self.fake.url)
        return server.Tools(mm, **kw)

    def rpc(self, method, params=None, tools=None, id=1):
        msg = {"jsonrpc": "2.0", "id": id, "method": method}
        if params is not None:
            msg["params"] = params
        return server.handle_payload(msg, tools or self.tools())

    def call(self, name, arguments=None, tools=None):
        """Calls a tool through JSON-RPC and returns its result object."""
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments or {}}, tools)
        self.assertNotIn("error", resp)
        return resp["result"]

    def ok(self, name, arguments=None, tools=None):
        result = self.call(name, arguments, tools)
        self.assertFalse(result["isError"], result)
        return result["content"][0]["text"]

    def err(self, name, arguments=None, tools=None):
        result = self.call(name, arguments, tools)
        self.assertTrue(result["isError"], result)
        return result["content"][0]["text"]

    def sent(self, method, path_prefix):
        """Requests the fake Mattermost received for `method` on paths starting with `path_prefix`."""
        return [r for r in self.fake.requests if r["method"] == method and r["path"].startswith(path_prefix)]

    # -- HTTP helpers --------------------------------------------------------
    def http(self, **extra):
        env = {"MATTERMOST_URL": SITE, "MATTERMOST_API_URL": self.fake.url, "MCP_PUBLIC_URL": PUBLIC}
        env.update(extra)
        srv = HttpServer(server, env)
        self.addCleanup(srv.close)
        return srv
