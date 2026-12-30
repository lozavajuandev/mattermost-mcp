#!/usr/bin/env python3
"""
MCP server for Mattermost: lets an agent (Claude, Codex, Grok...) read and send
Mattermost messages **as the user who authenticates**.

No dependencies: Python standard library only (>= 3.9).

stdio mode (local, single user):
  MATTERMOST_URL=https://chat.example.com MATTERMOST_TOKEN=xxx python3 mattermost_mcp.py

http mode (public, multi-user):
  python3 mattermost_mcp.py --http --host 0.0.0.0 --port 8787
  Every request carries "Authorization: Bearer <Mattermost token>": an OAuth token
  issued by Mattermost (the regular login from Claude/ChatGPT/etc.) or a personal
  access token (for clients with a fixed header, such as Grok). This server stores
  no credentials: it forwards them to Mattermost, which makes the decision.

Environment variables:
  MATTERMOST_URL          public Mattermost URL (and OAuth issuer)               (required)
  MATTERMOST_API_URL      internal URL for the API, e.g. http://mattermost:8065  (optional)
  MATTERMOST_TOKEN        stdio only: personal access token                      (required in stdio)
  MATTERMOST_TEAM         default team                                           (optional)
  MATTERMOST_SIGNATURE    text appended to every message sent                    (optional)
  MATTERMOST_READ_ONLY    "1", "true" or "yes" removes the tools that write      (optional)
  MATTERMOST_PEOPLE_PATH  path of a company directory endpoint on the Mattermost server,
                          e.g. /plugins/com.example.directory/api/v1/people;
                          enables the find_people tool                           (optional)
  MCP_LANG                language of everything users and the model read: en (default) or es
  MCP_PUBLIC_URL          http only: public URL of the endpoint, e.g. https://chat.example.com/mcp
  MCP_RATE_LIMIT          http only: calls per minute and user (default 60)
  MCP_HOST, MCP_PORT      http only: where to listen, same as --host and --port (127.0.0.1, 8787)
"""

import argparse
import base64
import collections
import hashlib
import html
import http.client
import json
import mimetypes
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVER_NAME = "mattermost-mcp"
SERVER_VERSION = "0.4.0"
PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
ID_RE = re.compile(r"^[a-z0-9]{26}$")
MAX_BODY = 30 * 1024 * 1024          # whole HTTP request (base64 attachments included)
MAX_FILE = 20 * 1024 * 1024          # each attachment, once decoded


def log(*a):
    print("[mattermost-mcp]", *a, file=sys.stderr, flush=True)


def client_name(payload):
    """The client name announced in `initialize`, made safe for one log line: it is text chosen by
    the client, so anything that is not printable (line breaks, terminal escapes) becomes a space."""
    try:
        name = payload["params"]["clientInfo"]["name"]
    except (KeyError, TypeError, IndexError):
        return "?"
    if not isinstance(name, str):
        return "?"
    return "".join(ch if ch.isprintable() else " " for ch in name).strip()[:60] or "?"


# --------------------------------------------------------------------------- #
# Languages: English literals in the code, Spanish looked up in the ES table
# --------------------------------------------------------------------------- #
def pick_lang(value):
    """MCP_LANG: 'es' selects Spanish; anything else (unset, unknown) is English."""
    return "es" if (value or "").strip().lower() == "es" else "en"


LANG = pick_lang(os.environ.get("MCP_LANG"))

ES = {
    # -- Mattermost client
    "Mattermost session invalid or expired": "Sesión de Mattermost no válida o caducada",
    "Mattermost {code} on {method} {path}: {detail}": "Mattermost {code} en {method} {path}: {detail}",
    "Could not connect to Mattermost: {reason}": "No se pudo conectar con Mattermost: {reason}",
    "User @{username} does not exist": "No existe el usuario @{username}",
    "Your user does not belong to any team": "Tu usuario no pertenece a ningún equipo",
    "You belong to several teams; specify 'team'. Teams: ": "Tienes varios equipos; indica 'team'. Equipos: ",
    "You do not belong to team '{name}'": "No perteneces al equipo '{name}'",
    "Missing channel": "Falta el canal",
    "Cannot find channel '{ref}' (or you are not a member)": "No encuentro el canal '{ref}' (o no eres miembro)",
    "group ": "grupo ",
    "file": "fichero",
    " (reply to {root_id})": " (respuesta a {root_id})",
    " [+{n} attachment(s)]": " [+{n} adjunto(s)]",
    "(no messages)": "(sin mensajes)",
    "{name} is not a valid Mattermost id (26 lowercase letters or digits)":
        "{name} no es un id de Mattermost válido (26 letras minúsculas o dígitos)",

    # -- tool and schema descriptions
    "Target channel. Formats: '@username' (direct message), '@alice,@bob' (group), "
    "'channel-name' or '~channel-name', 'team/channel-name', the display name, or the id.":
        "Canal destino. Formatos: '@usuario' (mensaje directo), '@ana,@luis' (grupo), "
        "'nombre-canal' o '~nombre-canal', 'equipo/nombre-canal', el nombre visible, o el id.",
    "Paths of local files to attach (optional, max. 10)": "Rutas de ficheros locales a adjuntar (opcional, máx. 10)",
    "Attachments (optional, max. 10, 20 MB each)": "Adjuntos (opcional, máx. 10, 20 MB cada uno)",
    "Content in base64": "Contenido en base64",
    "Returns the Mattermost user this connector acts on behalf of, and their teams.":
        "Devuelve el usuario de Mattermost en cuyo nombre actúa este conector y sus equipos.",
    "Lists the channels I am a member of (public, private, direct and group).":
        "Lista los canales en los que soy miembro (públicos, privados, directos y grupos).",
    "Team name (optional)": "Nombre del equipo (opcional)",
    "Text to filter by name (optional)": "Texto para filtrar por nombre (opcional)",
    "Company directory: finds people by name, job title, department or extension, who knows about a "
    "topic, who is absent today, or the members of a department. Returns job title, department, "
    "manager, phone numbers, @username and absences. Use it to work out who to write to.":
        "Directorio de la empresa: busca personas por nombre, puesto, "
        "departamento o extensión, quién sabe de un tema, quién está ausente hoy, o los miembros "
        "de un departamento. Devuelve puesto, departamento, responsable, teléfonos, @usuario y "
        "ausencias. Úsalo para saber a quién escribir.",
    "Name, job title, department or extension": "Nombre, puesto, departamento o extensión",
    "Topic: who knows about this (instead of query)": "Tema: quién sabe de esto (en lugar de query)",
    "Members of this department (instead of query)": "Miembros de este departamento (en lugar de query)",
    "true = who is absent today": "true = quién está ausente hoy",
    "Searches users by first name, last name or username, to work out who to write to.":
        "Busca usuarios por nombre, apellido o username para saber a quién escribir.",
    "Reads the latest messages of a channel or direct conversation.":
        "Lee los últimos mensajes de un canal o conversación directa.",
    "Reads a whole thread, given the id of any of its messages.":
        "Lee un hilo completo a partir del id de cualquiera de sus mensajes.",
    "Searches messages with the Mattermost search syntax (from:, in:, after:, \"phrase\"...).":
        "Busca mensajes con la sintaxis de Mattermost (from:, in:, after:, \"frase\"...).",
    "Sends a message to a channel, a user (DM) or a group, ON BEHALF OF THE authenticated USER. "
    "Supports Markdown, thread replies and attachments.":
        "Envía un mensaje a un canal, a un usuario (DM) o a un grupo, EN NOMBRE DEL USUARIO "
        "autenticado. Admite Markdown, respuestas en hilo y adjuntos.",
    "Text (Markdown). Use @username to mention someone.": "Texto (Markdown). Usa @usuario para mencionar.",
    "Id of a message, to reply in its thread (optional)": "Id de un mensaje para responder en su hilo (opcional)",
    "Edits the text of one of your own messages.": "Edita el texto de un mensaje propio.",
    "Adds an emoji reaction to a message (e.g. 'thumbsup', 'white_check_mark').":
        "Añade una reacción con emoji a un mensaje (p. ej. 'thumbsup', 'white_check_mark').",

    # -- tool results and errors
    "Unknown or disabled tool: {name}": "Herramienta desconocida o desactivada: {name}",
    "Acting as @{username}": "Actúo como @{username}",
    "\nServer: {site}\nTeams: {teams}": "\nServidor: {site}\nEquipos: {teams}",
    "public": "público",
    "private": "privado",
    "direct": "directo",
    "group": "grupo",
    "Team {name}:\n": "Equipo {name}:\n",
    "(none)": "(ninguno)",
    "Specify query, skill, department or absent_today": "Indica query, skill, department o absent_today",
    "The directory is not available (plugin not installed or disabled)":
        "El directorio no está disponible (plugin sin instalar o desactivado)",
    "Directory not available ({code})": "Directorio no disponible ({code})",
    "No results in the directory.": "Sin resultados en el directorio.",
    "{total} result(s):": "{total} resultado(s):",
    "manager: ": "responsable: ",
    "phone": "tel",
    "mobile": "móvil",
    "email": "correo",
    "location": "sede",
    "ABSENT until {date}": "AUSENTE hasta {date}",
    "ABSENT today": "AUSENTE hoy",
    "knows about: ": "sabe de: ",
    "No results": "Sin resultados",
    "On this server attachments are sent as {filename, content_base64}":
        "En este servidor los adjuntos van como {filename, content_base64}",
    "File {path} does not exist": "No existe el fichero {path}",
    "Invalid content_base64 in {filename}": "content_base64 inválido en {filename}",
    "Invalid attachment format": "Formato de adjunto no válido",
    "{name} exceeds 20 MB": "{name} supera los 20 MB",
    "The message is empty": "El mensaje está vacío",
    "The message you are replying to is in another channel": "El mensaje al que respondes está en otro canal",
    "Sent to {channel} as @{username}.\npost_id: {post_id}\nLink: {link}":
        "Enviado a {channel} como @{username}.\npost_id: {post_id}\nEnlace: {link}",
    "Message {post_id} edited.": "Mensaje {post_id} editado.",
    "Reaction :{emoji}: added.": "Reacción :{emoji}: añadida.",

    # -- JSON-RPC / MCP
    "Mattermost connector. Everything you send goes out under the authenticated user's name: "
    "write as they would, and confirm with the user before writing to other people unless they "
    "explicitly asked you to.":
        "Conector de Mattermost. Todo lo que envíes sale con el nombre del usuario autenticado: "
        "redacta como él y confirma con el usuario antes de escribir a otras personas si no te "
        "lo pidió explícitamente.",
    "Invalid request": "Petición inválida",
    "Invalid params": "Parámetros inválidos",
    "Method not supported: {method}": "Método no soportado: {method}",
    "Internal error": "Error interno",
    "Mattermost did not answer with JSON ({method} {path}). Check MATTERMOST_URL and MATTERMOST_API_URL.":
        "Mattermost no respondió con JSON ({method} {path}). Revisa MATTERMOST_URL y MATTERMOST_API_URL.",
    "Invalid JSON": "JSON inválido",

    # -- HTTP error bodies
    "Sign in with your Mattermost account": "Inicia sesión con tu cuenta de Mattermost",
    "This server only accepts POST (Streamable HTTP without SSE)":
        "Este servidor solo acepta POST (Streamable HTTP sin SSE)",
    "not found": "no encontrado",
    "Request too large": "Petición demasiado grande",
    "Too many attempts": "Demasiados intentos",
    "Mattermost token invalid or expired": "Token de Mattermost no válido o caducado",
    "User deactivated": "Usuario desactivado",
    "Rate limit reached": "Límite de peticiones alcanzado",
    "Mattermost session expired": "Sesión de Mattermost caducada",

    # -- exit messages
    "MATTERMOST_URL is missing": "Falta MATTERMOST_URL",
    "MATTERMOST_TOKEN is missing": "Falta MATTERMOST_TOKEN",
    "MATTERMOST_PEOPLE_PATH must be a path on the Mattermost server, starting with /":
        "MATTERMOST_PEOPLE_PATH debe ser una ruta del servidor de Mattermost que empiece por /",
    "In http mode set MCP_PUBLIC_URL (e.g. https://chat.example.com/mcp)":
        "En modo http define MCP_PUBLIC_URL (p. ej. https://chat.example.com/mcp)",

    # -- log lines (stderr)
    "stdio mode ready": "modo stdio listo",
    "send_message by @{username} -> {channel} (post {post_id})":
        "send_message por @{username} -> {channel} (post {post_id})",
    "edit_message by @{username} (post {post_id})": "edit_message por @{username} (post {post_id})",
    "internal error:": "error interno:",
    "token rejected from {ip}": "token rechazado desde {ip}",
    "session started by @{username} from {ip} ({client})": "sesión iniciada por @{username} desde {ip} ({client})",
    "http mode on {host}:{port}  ->  public: {public}  |  OAuth: {site}":
        "modo http en {host}:{port}  ->  público: {public}  |  OAuth: {site}",
}


def _(text):
    """Returns `text` (an English literal) in the language set by MCP_LANG."""
    return ES.get(text, text) if LANG == "es" else text


# --------------------------------------------------------------------------- #
# Mattermost API v4 client
# --------------------------------------------------------------------------- #
class MMError(Exception):
    pass


class MMAuthError(MMError):
    pass


def check_id(name, value):
    """Ids end up in URL paths, so only real Mattermost ids are let through."""
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise MMError(_("{name} is not a valid Mattermost id (26 lowercase letters or digits)").format(name=name))
    return value


def path_segment(text):
    """`text` as one segment of a URL path. "." and ".." are read as "here" and "one level up"
    however they are encoded, so a name that is one of them is never sent."""
    if text in (".", ".."):
        raise MMError(_("not found"))
    return urllib.parse.quote(text, safe="")


def read_json(resp, method, path):
    """The body of an answer of Mattermost. A web page here means the URL reaches something else."""
    try:
        return json.loads(resp.read().decode() or "null")
    except ValueError:
        raise MMError(_("Mattermost did not answer with JSON ({method} {path}). "
                        "Check MATTERMOST_URL and MATTERMOST_API_URL.").format(method=method, path=path))


def connection_problem(e):
    return MMError(_("Could not connect to Mattermost: {reason}").format(reason=getattr(e, "reason", None) or e))


class Mattermost:
    def __init__(self, site_url, token, default_team=None, api_url=None):
        self.site = site_url.rstrip("/")
        self.base = (api_url or site_url).rstrip("/") + "/api/v4"
        self.token = token
        self.default_team = default_team
        self._me = None
        self._users = {}
        self._teams = None

    # -- HTTP ---------------------------------------------------------------
    def req(self, method, path, body=None, query=None, raw=None, ctype=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Authorization": "Bearer " + self.token, "User-Agent": "mattermost-mcp",
                   "X-Requested-With": "XMLHttpRequest"}
        data = None
        if raw is not None:
            data, headers["Content-Type"] = raw, ctype
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return read_json(resp, method, path)
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode()).get("message", "")
            except Exception:
                msg = ""
            if e.code == 401:
                raise MMAuthError(_("Mattermost session invalid or expired"))
            raise MMError(_("Mattermost {code} on {method} {path}: {detail}").format(
                code=e.code, method=method, path=path, detail=msg or e.reason))
        except (OSError, http.client.HTTPException) as e:  # refused, timed out, cut half way
            raise connection_problem(e)

    # -- users --------------------------------------------------------------
    def me(self):
        if not self._me:
            self._me = self.req("GET", "/users/me")
            self._users[self._me["id"]] = self._me
        return self._me

    def user_by_name(self, username):
        username = username.lstrip("@").strip()
        try:
            u = self.req("GET", f"/users/username/{path_segment(username)}")
        except MMAuthError:
            raise
        except MMError:
            raise MMError(_("User @{username} does not exist").format(username=username))
        self._users[u["id"]] = u
        return u

    def usernames(self, ids):
        missing = [i for i in set(ids) if i not in self._users]
        if missing:
            for u in self.req("POST", "/users/ids", body=missing) or []:
                self._users[u["id"]] = u
        return {i: self._users.get(i, {}).get("username", i) for i in ids}

    # -- teams and channels -------------------------------------------------
    def teams(self):
        if self._teams is None:
            self._teams = self.req("GET", "/users/me/teams") or []
        return self._teams

    def team(self, name=None):
        name = name or self.default_team
        teams = self.teams()
        if not teams:
            raise MMError(_("Your user does not belong to any team"))
        if not name:
            if len(teams) == 1:
                return teams[0]
            raise MMError(_("You belong to several teams; specify 'team'. Teams: ")
                          + ", ".join(t["name"] for t in teams))
        for t in teams:
            if name in (t["name"], t["id"], t["display_name"]):
                return t
        raise MMError(_("You do not belong to team '{name}'").format(name=name))

    def resolve_channel(self, ref, team=None):
        """Accepts: a channel id, '@user' (DM), '@a,@b' (group),
        'name', '~name', 'team/name' or the display name."""
        ref = (ref or "").strip()
        if not ref:
            raise MMError(_("Missing channel"))
        if ref.startswith("@"):
            names = [n.strip() for n in ref.split(",") if n.strip()]
            ids = [self.user_by_name(n)["id"] for n in names]
            me = self.me()["id"]
            if len(ids) == 1:
                return self.req("POST", "/channels/direct", body=[me, ids[0]])
            return self.req("POST", "/channels/group", body=sorted({me, *ids}))
        if ID_RE.match(ref):
            try:
                return self.req("GET", f"/channels/{ref}")
            except MMAuthError:
                raise
            except MMError:
                pass
        ref = ref.lstrip("~")
        if "/" in ref:
            team, ref = ref.split("/", 1)
        teams = [self.team(team)] if (team or self.default_team) else self.teams()
        for t in teams:
            try:
                return self.req("GET", f"/teams/{t['id']}/channels/name/{path_segment(ref)}")
            except MMAuthError:
                raise
            except MMError:
                pass
        low = ref.lower()
        for t in teams:
            for c in self.req("GET", f"/users/me/teams/{t['id']}/channels") or []:
                if (c.get("display_name") or "").lower() == low:
                    return c
        raise MMError(_("Cannot find channel '{ref}' (or you are not a member)").format(ref=ref))

    def channel_label(self, c):
        if c["type"] == "D":
            me = self.me()["id"]
            other = [i for i in c["name"].split("__") if i != me] or [me]
            return "@" + self.usernames(other)[other[0]]
        if c["type"] == "G":
            return _("group ") + (c.get("display_name") or c["name"])
        return "~" + c["name"]

    # -- messages -----------------------------------------------------------
    def upload(self, channel_id, fname, content):
        fname = os.path.basename(fname) or _("file")
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        safe = fname.replace('"', "").replace("\r", "").replace("\n", "")
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"channel_id\"\r\n\r\n{channel_id}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{safe}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        res = self.req("POST", "/files", raw=body, ctype=f"multipart/form-data; boundary={boundary}")
        return res["file_infos"][0]["id"]

    def permalink(self, post, channel):
        if channel.get("team_id"):
            team_name = self.req("GET", f"/teams/{channel['team_id']}")["name"]
        else:
            ts = self.teams()
            team_name = ts[0]["name"] if ts else ""
        return f"{self.site}/{team_name}/pl/{post['id']}"

    def fmt_posts(self, order, posts):
        names = self.usernames([posts[p]["user_id"] for p in order])
        lines = []
        for pid in order:
            p = posts[pid]
            ts = datetime.fromtimestamp(p["create_at"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            thread = _(" (reply to {root_id})").format(root_id=p["root_id"]) if p.get("root_id") else ""
            files = _(" [+{n} attachment(s)]").format(n=len(p.get("file_ids") or [])) if p.get("file_ids") else ""
            lines.append(f"[{ts}] @{names[p['user_id']]} (post {pid}){thread}{files}:\n{p.get('message', '')}")
        return "\n\n".join(lines) or _("(no messages)")


# --------------------------------------------------------------------------- #
# MCP tools
# --------------------------------------------------------------------------- #
CHANNEL_HELP = ("Target channel. Formats: '@username' (direct message), '@alice,@bob' (group), "
                "'channel-name' or '~channel-name', 'team/channel-name', the display name, or the id.")


def files_schema(local_files):
    if local_files:
        return {"type": "array", "items": {"type": "string"},
                "description": _("Paths of local files to attach (optional, max. 10)")}
    return {"type": "array", "description": _("Attachments (optional, max. 10, 20 MB each)"),
            "items": {"type": "object", "properties": {
                "filename": {"type": "string"},
                "content_base64": {"type": "string", "description": _("Content in base64")}},
                "required": ["filename", "content_base64"]}}


def tool_defs(local_files):
    return [
        {"name": "whoami",
         "description": _("Returns the Mattermost user this connector acts on behalf of, and their teams."),
         "inputSchema": {"type": "object", "properties": {}},
         "annotations": {"readOnlyHint": True}},
        {"name": "list_channels",
         "description": _("Lists the channels I am a member of (public, private, direct and group)."),
         "inputSchema": {"type": "object", "properties": {
             "team": {"type": "string", "description": _("Team name (optional)")},
             "filter": {"type": "string", "description": _("Text to filter by name (optional)")}}},
         "annotations": {"readOnlyHint": True}},
        # Only offered when MATTERMOST_PEOPLE_PATH is set (see Tools.enabled).
        {"name": "find_people",
         "description": _("Company directory: finds people by name, job title, department or extension, who knows about a "
                          "topic, who is absent today, or the members of a department. Returns job title, department, "
                          "manager, phone numbers, @username and absences. Use it to work out who to write to."),
         "inputSchema": {"type": "object", "properties": {
             "query": {"type": "string", "description": _("Name, job title, department or extension")},
             "skill": {"type": "string", "description": _("Topic: who knows about this (instead of query)")},
             "department": {"type": "string", "description": _("Members of this department (instead of query)")},
             "absent_today": {"type": "boolean", "description": _("true = who is absent today")},
             "limit": {"type": "integer", "default": 15, "maximum": 50}}},
         "annotations": {"readOnlyHint": True}},
        {"name": "search_users",
         "description": _("Searches users by first name, last name or username, to work out who to write to."),
         "inputSchema": {"type": "object", "properties": {"term": {"type": "string"}}, "required": ["term"]},
         "annotations": {"readOnlyHint": True}},
        {"name": "read_messages",
         "description": _("Reads the latest messages of a channel or direct conversation."),
         "inputSchema": {"type": "object", "properties": {
             "channel": {"type": "string", "description": _(CHANNEL_HELP)},
             "limit": {"type": "integer", "default": 20, "maximum": 200},
             "team": {"type": "string"}}, "required": ["channel"]},
         "annotations": {"readOnlyHint": True}},
        {"name": "read_thread",
         "description": _("Reads a whole thread, given the id of any of its messages."),
         "inputSchema": {"type": "object", "properties": {"post_id": {"type": "string"}}, "required": ["post_id"]},
         "annotations": {"readOnlyHint": True}},
        {"name": "search_messages",
         "description": _("Searches messages with the Mattermost search syntax (from:, in:, after:, \"phrase\"...)."),
         "inputSchema": {"type": "object", "properties": {
             "terms": {"type": "string"}, "team": {"type": "string"},
             "limit": {"type": "integer", "default": 20}}, "required": ["terms"]},
         "annotations": {"readOnlyHint": True}},
        {"name": "send_message",
         "description": _("Sends a message to a channel, a user (DM) or a group, ON BEHALF OF THE authenticated USER. "
                          "Supports Markdown, thread replies and attachments."),
         "inputSchema": {"type": "object", "properties": {
             "channel": {"type": "string", "description": _(CHANNEL_HELP)},
             "message": {"type": "string", "description": _("Text (Markdown). Use @username to mention someone.")},
             "reply_to": {"type": "string", "description": _("Id of a message, to reply in its thread (optional)")},
             "files": files_schema(local_files),
             "team": {"type": "string"}}, "required": ["channel", "message"]},
         "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True}},
        {"name": "edit_message",
         "description": _("Edits the text of one of your own messages."),
         "inputSchema": {"type": "object", "properties": {
             "post_id": {"type": "string"}, "message": {"type": "string"}}, "required": ["post_id", "message"]},
         "annotations": {"readOnlyHint": False, "destructiveHint": True}},
        {"name": "add_reaction",
         "description": _("Adds an emoji reaction to a message (e.g. 'thumbsup', 'white_check_mark')."),
         "inputSchema": {"type": "object", "properties": {
             "post_id": {"type": "string"}, "emoji": {"type": "string"}}, "required": ["post_id", "emoji"]},
         "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    ]


WRITE_TOOLS = {"send_message", "edit_message", "add_reaction"}


class Tools:
    def __init__(self, mm, signature="", read_only=False, local_files=True, people_path=None):
        self.mm, self.signature, self.read_only, self.local_files = mm, signature, read_only, local_files
        self.people_path = people_path

    def enabled(self, name):
        if name == "find_people":
            return bool(self.people_path)
        return not (self.read_only and name in WRITE_TOOLS)

    def list(self):
        return [t for t in tool_defs(self.local_files) if self.enabled(t["name"])]

    def call(self, name, a):
        fn = getattr(self, "t_" + str(name), None)
        if not fn or not self.enabled(name):
            raise MMError(_("Unknown or disabled tool: {name}").format(name=name))
        return fn(**(a or {}))

    def t_whoami(self):
        me = self.mm.me()
        teams = ", ".join(f"{t['display_name']} ({t['name']})" for t in self.mm.teams())
        name = f"{me.get('first_name', '')} {me.get('last_name', '')}".strip()
        return _("Acting as @{username}").format(username=me["username"]) + (f" — {name}" if name else "") + \
            _("\nServer: {site}\nTeams: {teams}").format(site=self.mm.site, teams=teams)

    def t_list_channels(self, team=None, filter=None):
        t = self.mm.team(team)
        chans = self.mm.req("GET", f"/users/me/teams/{t['id']}/channels") or []
        out = []
        for c in sorted(chans, key=lambda c: (c["type"], c.get("display_name") or c["name"])):
            label = self.mm.channel_label(c)
            disp = c.get("display_name") or ""
            if filter and filter.lower() not in (label + disp).lower():
                continue
            kind = {"O": _("public"), "P": _("private"), "D": _("direct"), "G": _("group")}.get(c["type"], c["type"])
            out.append(f"{label}  [{kind}]  {disp}  (id {c['id']})")
        return _("Team {name}:\n").format(name=t["name"]) + ("\n".join(out) or _("(none)"))

    def t_find_people(self, query=None, skill=None, department=None, absent_today=False, limit=15):
        q = {"limit": max(1, min(int(limit), 50))}
        if skill:
            q["skill"] = skill
        elif department:
            q["department"] = department
        elif absent_today:
            q["absent"] = "1"
        elif query:
            q["q"] = query
        else:
            raise MMError(_("Specify query, skill, department or absent_today"))
        url = self.mm.base.rsplit("/api/v4", 1)[0] + self.people_path + "?" + urllib.parse.urlencode(q)
        r = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.mm.token,
                                                 "X-Requested-With": "XMLHttpRequest"})
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                data = read_json(resp, "GET", self.people_path)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise MMAuthError(_("Mattermost session invalid or expired"))
            if e.code == 404:
                raise MMError(_("The directory is not available (plugin not installed or disabled)"))
            raise MMError(_("Directory not available ({code})").format(code=e.code))
        except (OSError, http.client.HTTPException) as e:
            raise connection_problem(e)
        people = data.get("people") or []
        if not people:
            return _("No results in the directory.")
        lines = [_("{total} result(s):").format(total=data.get("total", len(people)))]
        for p in people:
            bits = [p.get("name", "")]
            if p.get("mm_username"):
                bits.append("@" + p["mm_username"])
            bits += [x for x in (p.get("job_title"), p.get("department")) if x]
            if p.get("manager"):
                bits.append(_("manager: ") + p["manager"]
                            + (f" (@{p['manager_username']})" if p.get("manager_username") else ""))
            for k, label in (("work_phone", _("phone")), ("mobile", _("mobile")),
                             ("email", _("email")), ("location", _("location"))):
                if p.get(k):
                    bits.append(f"{label}: {p[k]}")
            if p.get("absent_until"):
                bits.append(_("ABSENT until {date}").format(date=p["absent_until"]))
            elif p.get("absent"):
                bits.append(_("ABSENT today"))
            if p.get("skills"):
                bits.append(_("knows about: ") + ", ".join(p["skills"]))
            lines.append("- " + " | ".join(bits))
        return "\n".join(lines)

    def t_search_users(self, term):
        users = self.mm.req("POST", "/users/search", body={"term": term, "limit": 20}) or []
        return "\n".join(
            f"@{u['username']} — {u.get('first_name', '')} {u.get('last_name', '')} {u.get('position', '')}".rstrip()
            for u in users if not u.get("delete_at")) or _("No results")

    def t_read_messages(self, channel, limit=20, team=None):
        c = self.mm.resolve_channel(channel, team)
        r = self.mm.req("GET", f"/channels/{c['id']}/posts", query={"per_page": max(1, min(int(limit), 200))})
        order = list(reversed(r.get("order", [])))
        return f"{self.mm.channel_label(c)}:\n\n" + self.mm.fmt_posts(order, r.get("posts", {}))

    def t_read_thread(self, post_id):
        r = self.mm.req("GET", f"/posts/{check_id('post_id', post_id)}/thread")
        posts = r.get("posts", {})
        return self.mm.fmt_posts(sorted(posts, key=lambda p: posts[p]["create_at"]), posts)

    def t_search_messages(self, terms, team=None, limit=20):
        t = self.mm.team(team)
        limit = max(1, min(int(limit), 100))
        r = self.mm.req("POST", f"/teams/{t['id']}/posts/search",
                        body={"terms": terms, "is_or_search": False, "per_page": limit, "page": 0})
        return self.mm.fmt_posts(r.get("order", [])[:limit], r.get("posts", {}))

    def _file_payloads(self, files):
        out = []
        for f in (files or [])[:10]:
            if isinstance(f, str):
                if not self.local_files:
                    raise MMError(_("On this server attachments are sent as {filename, content_base64}"))
                path = os.path.expanduser(f)
                if not os.path.isfile(path):
                    raise MMError(_("File {path} does not exist").format(path=path))
                with open(path, "rb") as fh:
                    out.append((os.path.basename(path), fh.read()))
            elif isinstance(f, dict):
                try:
                    content = base64.b64decode(f.get("content_base64", ""), validate=True)
                except (ValueError, TypeError):
                    raise MMError(_("Invalid content_base64 in {filename}").format(filename=f.get("filename")))
                out.append((str(f.get("filename") or _("file")), content))
            else:
                raise MMError(_("Invalid attachment format"))
            if len(out[-1][1]) > MAX_FILE:
                raise MMError(_("{name} exceeds 20 MB").format(name=out[-1][0]))
        return out

    def t_send_message(self, channel, message, reply_to=None, files=None, team=None):
        if not str(message).strip() and not files:
            raise MMError(_("The message is empty"))
        if reply_to:
            check_id("reply_to", reply_to)
        payloads = self._file_payloads(files)
        c = self.mm.resolve_channel(channel, team)
        if self.signature:
            message = f"{message}\n\n{self.signature}"
        post = {"channel_id": c["id"], "message": message}
        if reply_to:
            parent = self.mm.req("GET", f"/posts/{reply_to}")
            if parent["channel_id"] != c["id"]:
                raise MMError(_("The message you are replying to is in another channel"))
            post["root_id"] = parent.get("root_id") or parent["id"]
        if payloads:
            post["file_ids"] = [self.mm.upload(c["id"], n, b) for n, b in payloads]
        p = self.mm.req("POST", "/posts", body=post)
        log(_("send_message by @{username} -> {channel} (post {post_id})").format(
            username=self.mm.me()["username"], channel=self.mm.channel_label(c), post_id=p["id"]))
        return _("Sent to {channel} as @{username}.\npost_id: {post_id}\nLink: {link}").format(
            channel=self.mm.channel_label(c), username=self.mm.me()["username"],
            post_id=p["id"], link=self.mm.permalink(p, c))

    def t_edit_message(self, post_id, message):
        p = self.mm.req("PUT", f"/posts/{check_id('post_id', post_id)}/patch", body={"message": message})
        log(_("edit_message by @{username} (post {post_id})").format(
            username=self.mm.me()["username"], post_id=p["id"]))
        return _("Message {post_id} edited.").format(post_id=p["id"])

    def t_add_reaction(self, post_id, emoji):
        emoji = emoji.strip().strip(":")
        self.mm.req("POST", "/reactions", body={
            "user_id": self.mm.me()["id"], "post_id": post_id, "emoji_name": emoji})
        return _("Reaction :{emoji}: added.").format(emoji=emoji)


# --------------------------------------------------------------------------- #
# JSON-RPC / MCP
# --------------------------------------------------------------------------- #
INSTRUCTIONS = ("Mattermost connector. Everything you send goes out under the authenticated user's name: "
                "write as they would, and confirm with the user before writing to other people unless they "
                "explicitly asked you to.")


def handle_rpc(msg, tools):
    """Returns the JSON-RPC response, or None for a notification."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": _("Invalid request")}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": _("Invalid params")}}
    try:
        if method == "initialize":
            v = params.get("protocolVersion")
            result = {"protocolVersion": v if v in PROTOCOLS else PROTOCOLS[0],
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                      "instructions": _(INSTRUCTIONS)}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools.list()}
        elif method == "tools/call":
            try:
                text = tools.call(params.get("name"), params.get("arguments"))
                result = {"content": [{"type": "text", "text": text}], "isError": False}
            except MMAuthError:
                raise
            except (MMError, TypeError, ValueError, KeyError, AttributeError) as e:
                # The last four: an argument that is missing or of the wrong type. The caller can fix it.
                result = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        else:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32601, "message": _("Method not supported: {method}").format(method=method)}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except MMAuthError:
        raise
    except Exception as e:  # noqa
        log(_("internal error:"), repr(e))
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": _("Internal error")}}


def handle_payload(payload, tools):
    if isinstance(payload, list):
        if not payload:  # JSON-RPC 2.0: an empty batch is answered with one error, not with silence
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": _("Invalid request")}}
        out = [r for r in (handle_rpc(m, tools) for m in payload) if r is not None]
        return out or None
    return handle_rpc(payload, tools)


# --------------------------------------------------------------------------- #
# stdio mode
# --------------------------------------------------------------------------- #
def run_stdio(cfg):
    token = os.environ.get("MATTERMOST_TOKEN")
    if not token:
        sys.exit(_("MATTERMOST_TOKEN is missing"))
    mm = Mattermost(cfg["site"], token, cfg["team"], cfg["api"])
    tools = Tools(mm, cfg["signature"], cfg["read_only"], local_files=True, people_path=cfg["people_path"])
    # MCP's stdio transport is UTF-8 whatever the locale says (a Windows console would pick cp1252
    # and the first emoji would kill the process).
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    log(_("stdio mode ready"))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or nested too deep to read
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": _("Invalid JSON")}}
        else:
            try:
                resp = handle_payload(payload, tools)
            except MMAuthError as e:
                mid = payload.get("id") if isinstance(payload, dict) else None
                resp = {"jsonrpc": "2.0", "id": mid,
                        "result": {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}}
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


# --------------------------------------------------------------------------- #
# Public HTTP mode (OAuth with Mattermost as the authorization server)
# --------------------------------------------------------------------------- #
class RateLimiter:
    def __init__(self, per_minute):
        self.per_minute, self.hits, self.lock = per_minute, collections.defaultdict(collections.deque), threading.Lock()

    def allow(self, key, calls=1):
        """Counts `calls` against `key`, or counts nothing and returns False if they do not all fit."""
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) + calls > self.per_minute:
                return False
            q.extend([now] * calls)
            if len(self.hits) > 10000:
                for k in [k for k, v in self.hits.items() if not v]:
                    del self.hits[k]
            return True


class AuthCache:
    """token (hash) -> user, 60 s. Avoids asking Mattermost on every JSON-RPC message.
    An entry past its time is deleted when it is looked up or when anyone else signs in."""

    def __init__(self, ttl=60):
        self.ttl, self.data, self.lock = ttl, {}, threading.Lock()

    def get(self, key):
        with self.lock:
            v = self.data.get(key)
            if v and v[0] <= time.monotonic():
                del self.data[key]
                v = None
            return v[1] if v else None

    def put(self, key, user):
        with self.lock:
            now = time.monotonic()
            self.data = {k: v for k, v in self.data.items() if v[0] > now}
            self.data[key] = (now + self.ttl, user)

    def drop(self, key):
        with self.lock:
            self.data.pop(key, None)


# The landing page is a whole document, so both languages live side by side here
# instead of in the ES table.
LANDING = {"en": """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Mattermost MCP connector</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;color:#1f2328;background:#fff}}
code,pre{{background:#f3f4f6;border-radius:6px}}code{{padding:2px 5px}}pre{{padding:12px;overflow-x:auto}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}code,pre{{background:#161b22}}}}</style></head><body>
<h1>Mattermost MCP connector</h1>
<p>Lets your AI agent read and send messages on <a href="{site}">{site_host}</a> <strong>under your name</strong>.
You have to sign in with your Mattermost account; it cannot be used without one.</p>
<h2>Server URL</h2><pre>{url}</pre>
<h2>Claude, ChatGPT and clients with OAuth</h2>
<p>Add a custom connector with that URL. On connecting, the Mattermost login opens so you can authorize it.</p>
<h2>Grok and clients with a fixed header</h2>
<p>Create a <em>personal access token</em> in Mattermost (Profile → Security) and use it as
<code>Authorization: Bearer &lt;token&gt;</code>. Whoever holds that token writes as you: revoke it if it leaks.</p>
</body></html>""", "es": """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Conector MCP de Mattermost</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;color:#1f2328;background:#fff}}
code,pre{{background:#f3f4f6;border-radius:6px}}code{{padding:2px 5px}}pre{{padding:12px;overflow-x:auto}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}code,pre{{background:#161b22}}}}</style></head><body>
<h1>Conector MCP de Mattermost</h1>
<p>Permite que tu agente de IA lea y envíe mensajes en <a href="{site}">{site_host}</a> <strong>con tu nombre</strong>.
Hace falta iniciar sesión con tu cuenta de Mattermost; sin ella no se puede usar.</p>
<h2>URL del servidor</h2><pre>{url}</pre>
<h2>Claude, ChatGPT y clientes con OAuth</h2>
<p>Añade un conector personalizado con esa URL. Al conectar se abrirá el login de Mattermost para autorizarlo.</p>
<h2>Grok y clientes con cabecera fija</h2>
<p>Crea un <em>token de acceso personal</em> en Mattermost (Perfil → Seguridad) y úsalo como
<code>Authorization: Bearer &lt;token&gt;</code>. Quien tenga ese token escribe como tú: revócalo si se filtra.</p>
</body></html>"""}


def run_http(cfg, host, port):
    public = cfg["public_url"]
    if not public:
        sys.exit(_("In http mode set MCP_PUBLIC_URL (e.g. https://chat.example.com/mcp)"))
    pu = urllib.parse.urlparse(public)
    mcp_path = pu.path or "/mcp"
    origin = f"{pu.scheme}://{pu.netloc}"
    public = origin + mcp_path  # without a path the endpoint is /mcp: announce the URL that is served
    prm_path = "/.well-known/oauth-protected-resource" + (mcp_path if mcp_path != "/" else "")
    prm_url = origin + prm_path
    prm = {"resource": public, "authorization_servers": [cfg["site"]], "scopes_supported": ["user"],
           "bearer_methods_supported": ["header"], "resource_name": "Mattermost",
           "resource_documentation": public}
    auth_cache = AuthCache()
    limiter = RateLimiter(cfg["rate"])
    fail_limiter = RateLimiter(30)
    landing = LANDING[LANG].format(site=html.escape(cfg["site"]),
                                   site_host=html.escape(urllib.parse.urlparse(cfg["site"]).netloc),
                                   url=html.escape(public)).encode()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "mattermost-mcp"
        sys_version = ""

        def log_message(self, fmt, *a):
            pass

        def client_ip(self):
            # The reverse proxy appends the real client IP at the end of X-Forwarded-For;
            # everything before it is controlled by the client.
            return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()

        def _send(self, code, obj=None, extra=None, ctype="application/json"):
            if obj is None:
                body = b""
            elif isinstance(obj, bytes):
                body = obj
            else:
                body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            if body:
                self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _cors(self):
            return {"Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type, Mcp-Session-Id, Mcp-Protocol-Version",
                    "Access-Control-Expose-Headers": "Mcp-Session-Id, WWW-Authenticate",
                    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS"}

        def _unauthorized(self, desc=None):
            desc = desc or _("Sign in with your Mattermost account")
            ascii_desc = unicodedata.normalize("NFKD", desc).encode("ascii", "ignore").decode()
            hdr = (f'Bearer realm="mattermost-mcp", resource_metadata="{prm_url}", scope="user", '
                   f'error="invalid_token", error_description="{ascii_desc}"')
            self._send(401, {"error": "invalid_token", "error_description": desc},
                       {"WWW-Authenticate": hdr, **self._cors()})

        def do_OPTIONS(self):
            self._send(204, None, self._cors())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in (prm_path, "/.well-known/oauth-protected-resource"):
                return self._send(200, prm, self._cors())
            if path == "/health" or path == mcp_path + "/health":
                return self._send(200, {"status": "ok", "version": SERVER_VERSION})
            if path == mcp_path and "text/html" in self.headers.get("Accept", ""):
                return self._send(200, landing, ctype="text/html; charset=utf-8")
            if path == mcp_path:
                return self._send(405, {"error": _("This server only accepts POST (Streamable HTTP without SSE)")},
                                  {"Allow": "POST, DELETE", **self._cors()})
            self._send(404, {"error": _("not found")})

        def do_DELETE(self):
            self._send(204 if self.path.split("?")[0] == mcp_path else 404, None, self._cors())

        def do_POST(self):
            # ALWAYS read the body before answering: with keep-alive (reverse proxies reuse
            # connections) an unread body would be mixed up with the next request.
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self.close_connection = True
                return self._send(413, {"error": _("Request too large")}, {"Connection": "close"})
            raw = self.rfile.read(n) if n else b""
            if self.path.split("?")[0] != mcp_path:
                return self._send(404, {"error": _("not found")})
            ip = self.client_ip()
            auth = self.headers.get("Authorization", "")
            if not auth.lower().startswith("bearer ") or len(auth) < 20:
                return self._unauthorized()
            token = auth[7:].strip()
            key = hashlib.sha256(token.encode()).hexdigest()

            user = auth_cache.get(key)
            if user is None:
                if not fail_limiter.allow("ip:" + ip):
                    return self._send(429, {"error": _("Too many attempts")}, {"Retry-After": "60"})
                try:
                    user = Mattermost(cfg["site"], token, api_url=cfg["api"]).req("GET", "/users/me")
                except MMAuthError:
                    log(_("token rejected from {ip}").format(ip=ip))
                    return self._unauthorized(_("Mattermost token invalid or expired"))
                except MMError as e:
                    return self._send(502, {"error": str(e)})
                if user.get("delete_at"):
                    return self._unauthorized(_("User deactivated"))
                auth_cache.put(key, user)

            if not limiter.allow("u:" + user["id"]):
                return self._send(429, {"error": _("Rate limit reached")}, {"Retry-After": "60"})

            try:
                payload = json.loads(raw or b"null")
            except (ValueError, RecursionError):  # not JSON, not UTF-8, or nested too deep to read
                return self._send(400, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32700, "message": _("Invalid JSON")}})
            # A batch counts as many calls as messages it carries (one is already counted above):
            # otherwise a single request could hold a thousand calls to Mattermost.
            more = len(payload) - 1 if isinstance(payload, list) else 0
            if more > 0 and not limiter.allow("u:" + user["id"], more):
                return self._send(429, {"error": _("Rate limit reached")}, {"Retry-After": "60"})

            mm = Mattermost(cfg["site"], token, cfg["team"], cfg["api"])
            mm._me = user
            mm._users[user["id"]] = user
            tools = Tools(mm, cfg["signature"], cfg["read_only"], local_files=False, people_path=cfg["people_path"])
            try:
                resp = handle_payload(payload, tools)
            except MMAuthError:
                auth_cache.drop(key)
                return self._unauthorized(_("Mattermost session expired"))
            extra = dict(self._cors())
            if isinstance(payload, dict) and payload.get("method") == "initialize":
                extra["Mcp-Session-Id"] = uuid.uuid4().hex
                log(_("session started by @{username} from {ip} ({client})").format(
                    username=user["username"], ip=ip,
                    client=client_name(payload)))
            if resp is None:
                return self._send(202, None, extra)
            self._send(200, resp, extra)

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    log(_("http mode on {host}:{port}  ->  public: {public}  |  OAuth: {site}").format(
        host=host, port=port, public=public, site=cfg["site"]))
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--http", action="store_true", help="serve over public HTTP (multi-user, OAuth)")
    ap.add_argument("--host", default=os.environ.get("MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8787")))
    args = ap.parse_args()

    site = os.environ.get("MATTERMOST_URL")
    if not site:
        sys.exit(_("MATTERMOST_URL is missing"))
    people_path = os.environ.get("MATTERMOST_PEOPLE_PATH", "").strip()
    if people_path and not people_path.startswith("/"):
        sys.exit(_("MATTERMOST_PEOPLE_PATH must be a path on the Mattermost server, starting with /"))
    cfg = {
        "site": site.rstrip("/"),
        "api": os.environ.get("MATTERMOST_API_URL") or None,
        "team": os.environ.get("MATTERMOST_TEAM") or None,
        "signature": os.environ.get("MATTERMOST_SIGNATURE", ""),
        "read_only": os.environ.get("MATTERMOST_READ_ONLY", "").lower() in ("1", "true", "yes"),
        "people_path": people_path or None,
        "public_url": os.environ.get("MCP_PUBLIC_URL", "").rstrip("/"),
        "rate": int(os.environ.get("MCP_RATE_LIMIT", "60")),
    }
    if args.http:
        run_http(cfg, args.host, args.port)
    else:
        run_stdio(cfg)


if __name__ == "__main__":
    main()
