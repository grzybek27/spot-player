#!/usr/bin/python3 -I
"""Panel "co teraz gra" i ustawienia aktualizacji. Dane z aplikacji Spotify przez MPRIS."""
import base64, glob, hashlib, hmac, json, os, re, secrets, subprocess, sys, threading, time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8080
STATE = "/var/lib/spotify-player"   # pisze tylko root: hasło, stan i przebieg aktualizacji
FLAGS = "/var/lib/spotify-panel"    # pisze panel: auto-update, update-now
SESSION_SECONDS = 12 * 3600
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel.html")
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; "
       "img-src https://i.scdn.co; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
EMPTY = {"state": "offline", "title": "", "artist": "", "album": "", "cover": "", "url": "",
         "position": 0, "length": 0, "sound": False}


def bus_address():
    for path in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(path) as f:
                if f.read().strip() != "spotify":
                    continue
            with open(os.path.dirname(path) + "/environ", "rb") as f:
                for item in f.read().split(b"\0"):
                    if item.startswith(b"DBUS_SESSION_BUS_ADDRESS="):
                        return item.split(b"=", 1)[1].decode()
        except OSError:
            continue
    return None


def sound_running():
    for path in glob.glob("/proc/asound/card*/pcm*p/sub0/status"):
        try:
            with open(path) as f:
                if f.readline().strip() == "state: RUNNING":
                    return True
        except OSError:
            pass
    return False


def read_now():
    now = dict(EMPTY)
    bus = bus_address()
    if not bus:
        return now
    try:
        out = subprocess.run(
            ["/usr/bin/dbus-send", "--session", "--print-reply", "--reply-timeout=3000",
             "--dest=org.mpris.MediaPlayer2.spotify", "/org/mpris/MediaPlayer2",
             "org.freedesktop.DBus.Properties.GetAll", "string:org.mpris.MediaPlayer2.Player"],
            env={"DBUS_SESSION_BUS_ADDRESS": bus, "LC_ALL": "C.UTF-8"},
            capture_output=True, text=True, errors="replace", timeout=5, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return now

    def text(key):
        m = re.search(r'string "%s"\s+variant\s+(?:array \[\s+)?string "(.*)"$' % re.escape(key), out, re.M)
        return m.group(1) if m else ""

    def number(key):
        m = re.search(r'string "%s"\s+variant\s+u?int64 (\d+)' % re.escape(key), out)
        return int(m.group(1)) / 1e6 if m else 0

    now["state"] = {"Playing": "playing", "Paused": "paused"}.get(text("PlaybackStatus"), "stopped")
    now.update(title=text("xesam:title"), artist=text("xesam:artist"), album=text("xesam:album"),
               position=number("Position"), length=number("mpris:length"), sound=sound_running())
    cover, url = text("mpris:artUrl"), text("xesam:url")
    now["cover"] = cover if cover.startswith("https://i.scdn.co/") else ""
    now["url"] = url if url.startswith("https://open.spotify.com/") else ""
    return now


lock, cached, cached_at = threading.Lock(), None, 0.0


def now_playing():
    """Jeden odczyt na sekundę, niezależnie od liczby otwartych stron."""
    global cached, cached_at
    with lock:
        if cached is None or time.monotonic() - cached_at > 1:
            cached, cached_at = read_now(), time.monotonic()
        age = time.monotonic() - cached_at
        return dict(cached, position=cached["position"] + (age if cached["state"] == "playing" else 0))


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def new_password():
    password = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(12))
    salt = secrets.token_bytes(16)
    path = os.path.join(STATE, "password")
    with open(path + ".part", "w") as f:
        f.write(base64.b64encode(salt).decode() + ":" + base64.b64encode(password_hash(password, salt)).decode())
    import shutil
    shutil.chown(path + ".part", "root", "spotify")
    os.chmod(path + ".part", 0o640)
    os.replace(path + ".part", path)
    print("Hasło do ustawień panelu:", password)


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


sessions, login_lock = {}, threading.Lock()


def login(password):
    """Po jednej próbie naraz, a zła trwa sekundę dłużej, więc zgadywanie nie ma sensu."""
    with login_lock:
        salt, _, digest = read_text(os.path.join(STATE, "password")).strip().partition(":")
        if digest and hmac.compare_digest(password_hash(password, base64.b64decode(salt)), base64.b64decode(digest)):
            now = time.monotonic()
            for old in [k for k, (end, _) in sessions.items() if end < now]:
                sessions.pop(old, None)
            token = secrets.token_urlsafe(32)
            sessions[token] = (now + SESSION_SECONDS, digest)
            return token
        time.sleep(1)
        return None


def settings():
    try:
        status = json.loads(read_text(os.path.join(STATE, "update-status.json")) or "{}")
    except ValueError:
        status = {}
    return {"auto": os.path.exists(os.path.join(FLAGS, "auto-update")),
            "waiting": os.path.exists(os.path.join(FLAGS, "update-now")),
            "commit": read_text(os.path.join(STATE, "commit")).strip()[:7],
            "status": status, "key": read_text(os.path.join(STATE, "deploy-key.pub")).strip()}


def set_flag(name, on):
    path = os.path.join(FLAGS, name)
    if on:
        with open(path, "w"):
            pass
    else:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "panel", "", 15

    def token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("panel")
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def logged_in(self):
        end, digest = sessions.get(self.token(), (0, ""))
        # Nowe hasło kończy stare sesje.
        return end > time.monotonic() and digest == read_text(os.path.join(STATE, "password")).strip().partition(":")[2]

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.reply(200, "text/html; charset=utf-8", read_text(PAGE).encode())
        elif path == "/api/now":
            self.json(200, now_playing())
        elif path == "/api/settings":
            if self.logged_in():
                self.json(200, settings())
            else:
                self.json(401, {"password_set": os.path.exists(os.path.join(STATE, "password"))})
        else:
            self.json(404, {"error": "Nie ma takiej strony"})

    def do_POST(self):
        self.close_connection = True
        # Wymagany JSON: obca strona nie wyśle go bez zgody przeglądarki (CORS), a cookie ma SameSite=Strict.
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self.json(415, {"error": "Oczekiwano JSON"})
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 <= size <= 4096:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.json(400, {"error": "Nieprawidłowe dane"})
        if self.path == "/api/login":
            token = login(str(data.get("password", ""))[:200])
            if not token:
                return self.json(403, {"error": "Złe hasło"})
            return self.json(200, settings(), f"panel={token}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Strict")
        if not self.logged_in():
            return self.json(401, {"error": "Zaloguj się"})
        if self.path == "/api/logout":
            sessions.pop(self.token(), None)
            return self.json(200, {}, "panel=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")
        if self.path == "/api/settings" and isinstance(data.get("auto"), bool):
            set_flag("auto-update", data["auto"])
            return self.json(200, settings())
        if self.path == "/api/update":
            set_flag("update-now", True)
            return self.json(200, settings())
        return self.json(404, {"error": "Nieznane polecenie"})

    def json(self, code, data, cookie=None):
        self.reply(code, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode(), cookie)

    def reply(self, code, kind, body, cookie=None):
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
            self.send_header(k, v)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if sys.argv[1:] == ["--new-password"]:
        new_password()
    else:
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
