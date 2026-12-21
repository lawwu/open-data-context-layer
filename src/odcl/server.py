"""`odcl serve`: the catalog over HTTP, and the web page that reads it.

Every read delegates to the `Catalog` operation of the same name, so the API answers exactly what the CLI and the
MCP tools answer. It runs on the standard library's threaded HTTP server, with one database connection per request.

    GET  /v1/overview
    GET  /v1/search?q=&kind=&layer=&limit=&retired=&tenant=&copies=&offset=    a definition stands for its copies
    GET  /v1/entries/{key}?tenant=               one entry in full; a definition read for one tenant with tenant=
    GET  /v1/entries/{key}/diff?since=&until=    what changed, each change labelled cosmetic, additive, semantic or breaking
    GET  /v1/entries/{key}/graph?direction=&depth=&projects=&level=   lineage as nodes and every edge, for the explorer
    GET  /v1/entries/{key}/measurements?limit=   a table's rows, size and freshness, the newest reading first
    GET  /v1/entries/{key}/quality?at=           the newest result of each data-quality test, as of a time
    GET  /v1/glossary?domain=                    every glossary term
    GET  /v1/popular?since=30d&limit=            the tables most read by query jobs
    GET  /v1/privacy/proposals?table=&all=&min_confidence=   columns that look like personal data, for review
    POST /v1/terms, POST /v1/domains             editor: add or change a term {name, description, synonyms, domain, owner, status} or a domain
    POST /v1/entries/{key}/terms, /domain        editor: {terms: [...]} a table or column means; {domain} of a table, project or term
    POST /v1/quality                             importer: {source, results: [{entry, test, status, failures, observed_at, run, kind, message}]}
    GET  /v1/entries/{key}/lineage?direction=    up, down or both
    GET  /v1/entries/{key}/used-by
    GET  /v1/entries/{key}/documents             the documents that describe it
    GET  /v1/entries/{key}/tenants?tenant=&limit=&offset= a definition's tenants: coverage, what differs rolled up, schema differences, rows
    GET  /v1/tables?layer=&system=&retired=&copies=&sort=&limit=&offset=  every table, with its columns and users counted (retired ones with retired=1)
    GET  /v1/tables/page?layer=&system=&sort=&limit=&offset=   one page of them: {tables, total, layers, systems}
    GET  /v1/privacy?pii_only=&table=             every column's personal-data flag, scrubbing, data category and retention
    GET  /v1/projects                            every project, with its uses and latest model version
    GET  /v1/projects/{name}/uses?upstream=
    GET  /v1/query-history?table=&since=7d&patterns=
    GET  /v1/datasets/{reference}/trace
    GET  /v1/models?project=
    GET  /v1/models/{name}/versions/{version}/trace
    GET  /v1/runs?system=&limit=&offset=
    POST /api/v1/lineage                         an OpenLineage event (the path OpenLineage's HTTP transport uses)

Who is asking, and what they may do (see `odcl.users`):

    GET  /v1/me                                  the signed-in user, or null
    GET  /v1/me/tokens, POST /v1/me/tokens       your API tokens; make one (shown once)
    POST /v1/me/tokens/{id}/revoke
    GET  /v1/users, POST /v1/users               admin: every user; make one (a person, or a service user for importers)
    POST /v1/users/{name}                        admin: change a user's role, or disable them
    GET  /v1/alerts/subscriptions                your alert subscriptions (an admin's: all of them)
    POST /v1/alerts/subscriptions                editor: {project | owner | all, channel, address, min_severity}
    POST /v1/alerts/subscriptions/{id}/remove    editor
    POST /v1/alerts/send                         importer: send what is new ({"dry_run": true} to only say)
    POST /v1/users/{name}/tokens                 admin: a token for a user, such as a service user
    POST /v1/projects                            editor: register a project
    POST /v1/projects/{name}/uses                editor: record that a project used tables or columns
    POST /v1/privacy                             editor: privacy fields of tables or columns
    POST /v1/entries/{key}/created-by            editor: what created a table
    POST /v1/entries/{key}/references            editor: a column's foreign keys
    POST /v1/entries/{key}/instances             editor: a definition table's copies
    POST /v1/coverage                            importer: which tenants have a definition's table ({rows, definition, replace})
    POST /v1/models/{name}/versions/{version}/relied-on   editor: documents a model version relied on

A caller signs in with an API token (`Authorization: Bearer odcl_...`) or, with single sign-on set up (`odcl.sso`),
in the browser. Writes always need a signed-in user whose role allows them. Reads need one only with
`--require-sign-in` or single sign-on; otherwise anyone who can reach the server can read the catalog, which is why it
listens on 127.0.0.1 unless told otherwise. OpenLineage events are taken only with `--accept-lineage`, from an
importer's token or, when `ODCL_LINEAGE_TOKEN` is set, that token.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from functools import lru_cache
from importlib import resources
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import sso as single_sign_on
from . import users
from .operations import OPERATIONS, prepare
from .store import Catalog, CatalogError, require

MAX_BODY = 5 * 1024 * 1024
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
POLICY = "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
STATUS = {"not_found": 404, "database": 503, "schema": 503, "unauthorized": 401, "forbidden": 403, "exists": 409}


def _given(op, method: str, path: dict, query: dict, body) -> dict:
    """What a request says for each of an operation's params: from its path, its query (GET) or its JSON body (POST).
    A body field the operation does not take, or a required one left out, is refused."""
    given = dict(path)
    fields = {p.field: p for p in op.params if p.http is not None and p.name not in path}
    if method == "GET":
        given |= {p.name: query[f] for f, p in fields.items() if f in query}
        return given
    body = {} if body is None else body
    require(isinstance(body, dict), "body", "Send a JSON object")
    unknown = sorted(set(body) - set(fields))
    require(not unknown, "body", f"Unknown field{'s' if len(unknown) > 1 else ''} {', '.join(unknown)}; send {', '.join(fields)}")
    missing = [f for f, p in fields.items() if p.required and body.get(f) in (None, "", [])]
    require(not missing, "body", f"Send {', '.join(missing)}")
    for field, param in fields.items():
        if param.kind == "bool" and field in body:
            require(body[field] is not None, field, f"{field} must be true or false")
    return given | {p.name: body[f] for f, p in fields.items() if f in body}


def _route(op) -> tuple:
    method, path = op.http.split(" ", 1)
    pattern = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path)
    return (method, pattern, op.role, lambda c, m, q, b: op.run(c, **prepare(op, _given(op, method, m, q, b))))


# (method, pattern, role, handler(catalog, match, query, body)), one for each operation with an HTTP route. `anyone`
# needs no sign-in; `reader` needs one only when the server asks for sign-in; any other role always needs a signed-in
# user with that role or above.
ROUTES = [_route(op) for op in OPERATIONS if op.http]


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


@lru_cache(maxsize=8)
def _gzipped(body: bytes) -> bytes:
    return gzip.compress(body, compresslevel=9, mtime=0)


def _accepts_gzip(header: str | None) -> bool:
    """Whether an Accept-Encoding header takes gzip, and does not refuse it with q=0."""
    for part in (header or "").split(","):
        coding, _, params = part.strip().partition(";")
        if coding.strip().lower() in ("gzip", "*"):
            return not re.fullmatch(r"\s*q\s*=\s*0(\.0*)?\s*", params)
    return False


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # seconds a client may take to send a request: a slow one does not hold a thread for ever
    server_version = "odcl"
    dsn: str | None = None
    actor: str | None = None
    accept_lineage = False
    require_sign_in = False
    sso: single_sign_on.Settings | None = None

    def log_message(self, format, *args):  # noqa: A002 - the base class names it so
        if os.environ.get("ODCL_SERVE_LOG"):
            super().log_message(format, *args)

    # ---- responses -------------------------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, kind: str, extra: dict | None = None) -> None:
        self.send_response(status)
        headers = {"Content-Type": kind, "Content-Length": str(len(body)), "X-Content-Type-Options": "nosniff",
                   "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", **(extra or {})}
        for name, value in headers.items():
            for one in value if isinstance(value, list) else [value]:
                self.send_header(name, one)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, value) -> None:
        body, extra = json.dumps(value, default=str).encode(), {"Vary": "Accept-Encoding"}
        if len(body) > 1024 and _accepts_gzip(self.headers.get("Accept-Encoding")):
            body, extra["Content-Encoding"] = gzip.compress(body, compresslevel=6), "gzip"
        self._send(status, body, "application/json", extra)

    def _error(self, status: int, code: str, message: str) -> None:
        error = {"code": code, "message": message}
        if status == 401 and self.sso:
            error["sign_in"] = "/auth/login"
        self._json(status, {"error": error})

    def _redirect(self, location: str, cookies: list[str] | None = None, status: int = 302) -> None:
        self._send(status, b"", "text/plain; charset=utf-8", {"Location": location, **({"Set-Cookie": cookies} if cookies else {})})

    # ---- who is asking ---------------------------------------------------------------------------------------
    def _origin(self) -> str:
        """This server as the browser reaches it: from ODCL_OIDC_REDIRECT_URI when that is set (behind a proxy that
        ends TLS), else the Host the request came to. Never X-Forwarded-Host: anyone can send it."""
        if self.sso and self.sso.redirect_uri:
            url = urlsplit(self.sso.redirect_uri)
            return f"{url.scheme}://{url.netloc}"
        assert isinstance(self.server, ThreadingHTTPServer)
        return f"http://{self.headers.get('Host') or '%s:%s' % self.server.server_address[:2]}"

    def _same_origin(self, origin: str | None) -> bool:
        """Whether a request's Origin is this server's own page. Behind a proxy that rewrites Host, the public address
        ($ODCL_PUBLIC_URL, else ODCL_OIDC_REDIRECT_URI) is what the browser's Origin is compared with."""
        if not origin:
            return False
        said = urlsplit(origin)
        public = os.environ.get("ODCL_PUBLIC_URL") or (self.sso.redirect_uri if self.sso else None)
        if public:
            ours = urlsplit(public)
            return (said.scheme, said.netloc) == (ours.scheme, ours.netloc)
        return said.netloc == (self.headers.get("Host") or "")

    def _bearer(self) -> str | None:
        auth = self.headers.get("Authorization")
        if auth is None:
            return None
        if not auth.startswith("Bearer ") or not auth[7:].strip():
            raise Refused(401, "unauthorized", "Send a token as Authorization: Bearer TOKEN")
        return auth[7:].strip()

    def _identify(self, catalog: Catalog, token: str | None) -> None:
        """Sign the catalog in as the caller: the token's user, else (with single sign-on) the browser's session. A
        session counts for a change only when the change comes from this server's own page (its Origin), so another
        site cannot make one in a signed-in browser's name."""
        if token is not None:
            catalog.user = users.authenticate(catalog.db, token)
        elif self.sso and (secret := single_sign_on.read_cookie(self.headers.get("Cookie"), single_sign_on.SESSION_COOKIE)):
            if self.command not in ("GET", "HEAD") and not self._same_origin(self.headers.get("Origin")):
                raise Refused(403, "forbidden", "A change made with a browser session has to come from this server's own page")
            catalog.user = users.session_user(catalog.db, secret)
        if catalog.user:
            catalog.actor = catalog.user["name"]

    # ---- requests --------------------------------------------------------------------------------------------
    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        url = urlsplit(self.path)
        if url.path == "/auth/login":
            return self._login(url)
        if url.path == "/auth/callback":
            return self._callback(url)
        if url.path in STATIC:
            if url.path == "/" and self.sso and not self._signed_in_browser():
                return self._redirect("/auth/login?next=" + quote(single_sign_on.safe_next(url.path + (f"?{url.query}" if url.query else ""))))
            return self._static(url.path)
        self._route("GET", url)

    def _static(self, path: str) -> None:
        """The page, its script or its style. The script and style may be kept by the browser, which asks again each
        time and gets a 304 while they are unchanged; the page itself is never kept. Each is gzipped when the browser
        accepts that."""
        name, kind = STATIC[path]
        body = resources.files("odcl").joinpath("web", name).read_bytes()
        extra = {"Content-Security-Policy": POLICY, "X-Frame-Options": "DENY", "Vary": "Accept-Encoding"}
        if path != "/":
            tag = f'"{hashlib.sha256(body).hexdigest()[:20]}"'
            extra |= {"ETag": tag, "Cache-Control": "no-cache"}
            if tag in (self.headers.get("If-None-Match") or "").replace("W/", "").split(", "):
                self.send_response(304)
                for header, value in extra.items():
                    self.send_header(header, value)
                self.end_headers()
                return None
        if _accepts_gzip(self.headers.get("Accept-Encoding")):
            body, extra["Content-Encoding"] = _gzipped(body), "gzip"
        return self._send(200, body, kind, extra)

    def do_POST(self):  # noqa: N802
        url = urlsplit(self.path)
        if url.path in ("/api/v1/lineage", "/v1/lineage"):
            return self._lineage()
        if url.path == "/auth/logout":
            return self._logout()
        self._route("POST", url)

    def _route(self, method: str, url) -> None:
        path = url.path.rstrip("/") or "/"
        found = [(allowed, role, handler, match) for allowed, pattern, role, handler in ROUTES if (match := re.fullmatch(pattern, path))]
        if not found:
            return self._error(404, "not_found", f"Nothing at {path}")
        chosen = next((f for f in found if f[0] == method), None)
        if chosen is None:
            return self._error(405, "method", f"{path} answers {' and '.join(sorted({f[0] for f in found}))}")
        _, role, handler, match = chosen
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        params = {k: unquote(v) for k, v in match.groupdict().items()}
        # the body is read only once the caller is known to be allowed this, so no one is made to wait for one who is not
        self._answer(lambda c: handler(c, params, query, self._body() if method == "POST" else None), role, write=method == "POST")

    def _body(self):
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            raise Refused(413 if length.isdigit() else 411, "body", f"Send a body of at most {MAX_BODY} bytes with a Content-Length")
        raw = self.rfile.read(int(length))
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise Refused(400, "body", "The body is not JSON") from None

    def _answer(self, operation, role: str, created: bool = False, token: str | None = None, trusted: bool = False, write: bool = False) -> None:
        """Open the catalog as the caller, check they may do this, and answer what `operation` returns. `trusted`
        (the shared lineage token) lets an unsigned request through as the server's own actor. A caller who did not
        sign in is never taken for a direct connection, which may do anything: every write needs a signed-in user."""
        try:
            token = token if token is not None or trusted else self._bearer()
            with Catalog(self.dsn, actor=self.actor) as catalog:
                self._identify(catalog, token)
                catalog.anonymous = catalog.user is None and not trusted
                needs_user = role != "anyone" and (write or role != "reader" or self.require_sign_in or self.sso is not None)
                if needs_user and catalog.user is None and not trusted:
                    raise Refused(401, "unauthorized", "Sign in" + (" in the browser, or send" if self.sso else ": send") + " an API token as Authorization: Bearer TOKEN")
                if role != "anyone":
                    catalog.allow(role)
                result = operation(catalog)
        except Refused as e:
            return self._error(e.status, e.code, str(e))
        except CatalogError as e:
            return self._error(STATUS.get(e.code, 400), e.code, str(e))
        except Exception:  # noqa: BLE001 - anything else is this server's fault: say so, and keep the details in its log
            import traceback
            self.log_error("%s", traceback.format_exc())
            return self._error(500, "server", "Something went wrong in the server; its log says what")
        status = 201 if created and isinstance(result, dict) and result.get("change") == "recorded" else 200
        self._json(status, result)

    def _lineage(self) -> None:
        if not self.accept_lineage:
            return self._error(403, "read_only", "This server does not accept OpenLineage events. Start it with odcl serve --accept-lineage")
        try:
            bearer = self._bearer()
        except Refused as e:
            return self._error(e.status, e.code, str(e))
        shared = os.environ.get("ODCL_LINEAGE_TOKEN")
        trusted = bool(shared and bearer and hmac.compare_digest(bearer.encode(), shared.encode()))
        if not trusted and bearer is None and (shared or self.require_sign_in or self.sso):
            return self._error(401, "unauthorized", "Send the lineage token, or an importer's API token, as Authorization: Bearer TOKEN")
        if not trusted and bearer is None:
            try:
                with Catalog(self.dsn, actor=self.actor) as catalog:
                    someone = users.any_users(catalog.db)
            except CatalogError as e:
                return self._error(STATUS.get(e.code, 400), e.code, str(e))
            if someone:  # once there are users, events are written as one, or with the shared token
                return self._error(401, "unauthorized", "Send the lineage token (ODCL_LINEAGE_TOKEN), or an importer's API token, as Authorization: Bearer TOKEN")
        trusted = trusted or bearer is None  # no token is asked for, and no one has signed up: the server's own actor records it
        try:
            event = self._body()
        except Refused as e:
            return self._error(e.status, e.code, "Send one OpenLineage event: " + str(e))
        from . import openlineage
        self._answer(lambda c: openlineage.ingest(c, event), "importer", created=True, token=None if trusted else bearer, trusted=trusted)

    # ---- single sign-on ----------------------------------------------------------------------------------------
    def _signed_in_browser(self) -> bool:
        secret = single_sign_on.read_cookie(self.headers.get("Cookie"), single_sign_on.SESSION_COOKIE)
        if not secret:
            return False
        try:
            with Catalog(self.dsn, actor=self.actor) as catalog:
                return users.session_user(catalog.db, secret) is not None
        except CatalogError:
            return False

    def _login(self, url) -> None:
        if not self.sso:
            return self._error(404, "not_found", "Single sign-on is not set up on this server")
        try:
            location, cookie = single_sign_on.start_login(self.sso, self._origin(), parse_qs(url.query).get("next", ["/"])[-1])
        except CatalogError as e:
            return self._error(502, e.code, str(e))
        self._redirect(location, [cookie])

    def _problem(self, status: int, message: str) -> None:
        secure = self._origin().startswith("https:")
        self._send(status, (message + "\n").encode(), "text/plain; charset=utf-8", {"Set-Cookie": single_sign_on.clear_login_cookie(secure)})

    def _callback(self, url) -> None:
        if not self.sso:
            return self._error(404, "not_found", "Single sign-on is not set up on this server")
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        if query.get("error"):
            return self._problem(403, f"Signing in did not finish. The sign-in service said: {query.get('error_description') or query['error']}")
        origin = self._origin()
        try:
            who = single_sign_on.finish_login(self.sso, origin, query, self.headers.get("Cookie"))
        except CatalogError as e:
            if e.code == "sign_in":
                return self._problem(400, "This sign-in did not start in this browser. Open the page you wanted again, and sign in from there.")
            return self._problem(502, f"Could not finish signing in: {e}")
        try:
            with Catalog(self.dsn, actor=self.actor) as catalog:
                user = users.sign_in(catalog.db, who, single_sign_on.first_role(self.sso, who))
                secret = users.start_session(catalog.db, user["name"], self.sso.session_hours)
        except CatalogError as e:
            return self._problem(403 if e.code == "forbidden" else 503, f"You cannot sign in: {e}")
        secure = origin.startswith("https:")
        self._redirect(who["next"], [single_sign_on.cookie(single_sign_on.SESSION_COOKIE, secret, max_age=round(self.sso.session_hours * 3600), secure=secure),
                                     single_sign_on.clear_login_cookie(secure)])

    def _logout(self) -> None:
        """End this browser's session, and answer where to go next: the provider's own sign-out, where it offers one."""
        secret = single_sign_on.read_cookie(self.headers.get("Cookie"), single_sign_on.SESSION_COOKIE)
        if secret:
            try:
                with Catalog(self.dsn, actor=self.actor) as catalog:
                    users.end_session(catalog.db, secret)
            except CatalogError as e:
                return self._error(STATUS.get(e.code, 400), e.code, str(e))
        origin = self._origin()
        go = single_sign_on.logout_url(self.sso, origin) if self.sso else "/"
        body = json.dumps({"signed_out": True, "next": go}).encode()
        self._send(200, body, "application/json", {"Set-Cookie": single_sign_on.cookie(single_sign_on.SESSION_COOKIE, "", max_age=0, secure=origin.startswith("https:"))})


def make_server(dsn: str | None = None, *, host: str = "127.0.0.1", port: int = 8080, actor: str | None = None,
                accept_lineage: bool = False, require_sign_in: bool = False, sso: single_sign_on.Settings | None | bool = True) -> ThreadingHTTPServer:
    """A server ready to `serve_forever()`. The database is checked once now, so a wrong URL fails at start.

    Single sign-on is read from the environment (ODCL_OIDC_*) unless `sso` gives the settings, or False turns it off.
    With it on, every route needs a signed-in user."""
    settings = single_sign_on.settings() if sso is True else (sso or None)
    if settings:
        import jwt  # noqa: F401 - single sign-on needs the sso extra; say so at start, not at the first sign-in
        if host not in ("127.0.0.1", "localhost", "::1"):
            require((settings.redirect_uri or "").startswith("https://"), "sso",
                    "On an address others reach, single sign-on needs ODCL_OIDC_REDIRECT_URI set to this server's https:// address, "
                    "so its session cookie is sent only over TLS")
    with Catalog(dsn, actor=actor):
        pass
    handler = type("OdclHandler", (Handler,), {"dsn": dsn, "actor": actor or "openlineage", "accept_lineage": accept_lineage,
                                               "require_sign_in": require_sign_in or settings is not None, "sso": settings})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server
