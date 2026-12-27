"""Open the provisioned dashboards. Production links retain Grafana's own login.

The only reverse proxy is for a disposable simulator. Its target is a fixed
loopback port taken from that stack, never a URL supplied by a phone.
"""
import http.client
import json
import os
import secrets
import re
import time
from threading import Lock
from urllib.parse import urlsplit, unquote

DASH = {"NOC": "noc", "NOC_LEAD": "noc", "HVAC": "facilities",
        "ELEC": "facilities", "IT": "it", "SECURITY": "security", "MANAGER": "manager"}


def dashboard_links(env, local_base=None):
    simulation = env["RACKGUARD_MODE"] == "simulation"
    suffix = "-simulation" if simulation else ""
    overrides = {} if local_base else json.loads(os.getenv("RG_GRAFANA_URLS", "{}"))
    base = local_base or os.getenv("RG_GRAFANA_BASE_URL", "")
    links = {}
    for role, dashboard in DASH.items():
        uid = "rackguard-" + dashboard + suffix
        if env["RACKGUARD_MODE"] in {"room", "room-test"}:
            uid = "rackguard-room"
        fallback = f"{base.rstrip('/')}/d/{uid}?from=now-30m&to=now&refresh=5s" if base else ""
        url = overrides.get(role, overrides.get("NOC" if role == "NOC_LEAD" else "HVAC" if role == "ELEC" else role, fallback))
        if not isinstance(url, str) or not url:
            continue
        parts = urlsplit(url)
        if (parts.scheme == "https" or local_base) and parts.hostname and not parts.username and not parts.password:
            links[role] = url
    return links


def ensure_viewer(stack, env):
    """Create a dedicated local Viewer for this stack, never expose the admin through the API."""
    import requests
    from requests.auth import HTTPBasicAuth
    base = "http://127.0.0.1:" + str(int(env["GRAFANA_HOST_PORT"]))
    store = stack / ".local-grafana-viewer"
    with requests.Session() as client:
        client.trust_env = False
        if store.exists():
            user, password = json.loads(store.read_text(encoding="utf-8"))
        else:
            user, password = "viewer-" + secrets.token_hex(3), secrets.token_hex(8)
            admin = HTTPBasicAuth(env["GRAFANA_ADMIN_USER"], env["GRAFANA_ADMIN_PASSWORD"])
            added = client.post(base + "/api/admin/users", json={
                "name": "RackGuard local viewer", "login": user,
                "email": user + "@rackguard.invalid", "password": password,
            }, auth=admin, timeout=30, allow_redirects=False)
            added.raise_for_status()
            if not added.json().get("id"):
                raise ValueError("Grafana did not create a Viewer.")
            with store.open("x", encoding="utf-8") as f:
                json.dump([user, password], f)
        auth = HTTPBasicAuth(user, password)
        profile = client.get(base + "/api/user", auth=auth, timeout=20, allow_redirects=False)
        profile.raise_for_status()
        account = profile.json()
        orgs = client.get(base + "/api/user/orgs", auth=auth, timeout=20, allow_redirects=False)
        orgs.raise_for_status()
        teams = orgs.json()
        if account.get("isGrafanaAdmin", True) or not teams or any(o.get("role") != "Viewer" for o in teams):
            raise ValueError("The local Grafana account must only have Viewer access.")
        return user, password


class ViewerHandoff:
    """A single-use form connects an authenticated phone to its local Viewer."""
    def __init__(self, origin, viewer, password):
        self.origin = origin
        self.viewer = viewer
        self._password = password
        self._tickets = {}
        self._lock = Lock()

    def issue(self, role, expires):
        now = time.monotonic()
        ticket = secrets.token_hex(32)
        with self._lock:
            self._tickets = {k: v for k, v in self._tickets.items() if v[1] > now}
            if len(self._tickets) >= 64:
                self._tickets.pop(next(iter(self._tickets)))
            self._tickets[ticket] = (role, min(expires, now + 30))
        return ticket

    def consume(self, ticket):
        with self._lock:
            entry = self._tickets.pop(ticket, None)
        return entry[0] if entry and time.monotonic() < entry[1] else None

    def viewer_cookies(self, port):
        import requests
        # The target, login and role are all chosen by this laptop. Never
        # send the phone bearer, client cookies or a caller-supplied URL.
        base = f"http://127.0.0.1:{int(port)}"
        with requests.Session() as client:
            client.trust_env = False
            response = client.post(base + "/login", json={"user": self.viewer, "password": self._password},
                                   timeout=8, allow_redirects=False)
            if response.status_code != 200:
                raise ValueError("Viewer session unavailable")
            cookies = {c.name: c.value for c in response.cookies
                       if c.name in ("grafana_session", "grafana_session_expiry")
                       and re.fullmatch(r"[a-zA-Z0-9._~-]+", c.value)}
            if "grafana_session" not in cookies:
                raise ValueError("Missing Viewer session")
            return cookies

    def open(self, handler, api):
        if handler.command != "POST" or handler.headers.get("Host") != urlsplit(self.origin).netloc:
            return handler.send_error(403)
        if handler.headers.get("Origin") not in (None, "null", self.origin):
            return handler.send_error(403)
        if handler.headers.get("Transfer-Encoding") or handler.headers.get("Content-Length") != "71":
            return handler.send_error(400)
        match = re.fullmatch(rb"ticket=([0-9a-f]{64})", handler.rfile.read(71))
        role = self.consume(match[1].decode("ascii")) if match else None
        if not role or role not in api.grafana:
            return handler.send_error(403)
        # USB uses two ports on the same localhost. Simulation stays under
        # /grafana/ on the phone API. The redirect never carries the ticket.
        path = "/" if api.usb_role else "/grafana/"
        try:
            cookies = self.viewer_cookies(api.env["GRAFANA_HOST_PORT"])
        except Exception:
            # Leave Grafana's regular Viewer sign-in available for a rehearsal.
            cookies = {}
        if api.usb_role and time.monotonic() >= api.pair_until:
            return handler.send_error(403)
        handler.send_response(303)
        for name, value in cookies.items():
            flags = "; HttpOnly" if name == "grafana_session" else ""
            handler.send_header("Set-Cookie", f"{name}={value}; Path={path}; SameSite=Lax{flags}")
        handler.send_header("Location", api.grafana[role])
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.send_header("Content-Length", "0")
        handler.end_headers()


def proxy_simulator(handler, api):
    """Serve Grafana's own UI at /grafana/ with a separate Viewer login and no API bearer."""
    if api.mode != "simulation" or not getattr(api, "demo_token", None) or not getattr(api, "preview_origin", None):
        return handler.send_error(404)
    origin = api.preview_origin
    if handler.headers.get("Host") != urlsplit(origin).netloc:
        return handler.send_error(400)
    requested = urlsplit(handler.path)
    route = requested.path.removeprefix("/grafana")
    decoded = unquote(route)
    if (not route.startswith("/") or decoded.startswith("//") or "\\" in decoded or
            ".." in decoded.split("/") or any(ord(ch) < 32 for ch in decoded)):
        return handler.send_error(400)
    if route.startswith(("/api/admin", "/api/live/ws", "/api/user/auth-tokens", "/api/datasources/proxy")):
        return handler.send_error(403)
    if handler.headers.get("Transfer-Encoding"):
        return handler.send_error(400)
    body = b""
    if handler.command == "POST":
        if handler.headers.get("Origin", origin) != origin:
            return handler.send_error(403)
        if route not in {"/login", "/api/ds/query", "/api/frontend-metrics", "/api/frontend-metrics/"}:
            return handler.send_error(403)
        try:
            size = int(handler.headers.get("Content-Length", 0))
            if not 0 < size <= 1024 * 1024:
                return handler.send_error(413)
            body = handler.rfile.read(size)
            if route == "/login":
                login = json.loads(body)
                if not isinstance(login, dict) or login.get("user") != api.viewer_name or not api.viewer_name:
                    return handler.send_error(403)
        except (ValueError, TypeError):
            return handler.send_error(400)
    headers = {key: handler.headers[key] for key in
               ("Cookie", "Content-Type", "Accept", "Accept-Encoding", "User-Agent", "Origin", "X-Grafana-Org-Id",
                "X-Dashboard-Uid", "X-Panel-Id", "X-Grafana-Device-Id") if key in handler.headers}
    headers["Host"] = urlsplit(origin).netloc
    conn = http.client.HTTPConnection("127.0.0.1", int(api.env["GRAFANA_HOST_PORT"]), timeout=15)
    try:
        conn.request(handler.command, route + ("?" + requested.query if requested.query else ""), body, headers)
        response = conn.getresponse()
        handler.send_response(response.status)
        for name, value in response.getheaders():
            if name.lower() in ("content-type", "content-encoding", "content-length", "set-cookie", "location",
                                "x-content-type-options", "content-security-policy", "last-modified", "cache-control"):
                handler.send_header(name, value)
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            handler.wfile.write(chunk)
    except (OSError, http.client.HTTPException):
        handler.close_connection = True
    finally:
        conn.close()
