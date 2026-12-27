#!/usr/bin/python3 -I
"""Panel "co teraz gra" i ustawienia aktualizacji. Dane z aplikacji Spotify przez MPRIS."""
import base64, glob, hashlib, hmac, json, os, re, secrets, subprocess, sys, threading, time, urllib.parse, urllib.request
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


def command(name, *args):
    bus = bus_address()
    if bus:
        subprocess.run(["/usr/bin/dbus-send", "--session", "--print-reply", "--reply-timeout=3000",
                        "--dest=org.mpris.MediaPlayer2.spotify", "/org/mpris/MediaPlayer2",
                        "org.mpris.MediaPlayer2.Player." + name, *args],
                       env={"DBUS_SESSION_BUS_ADDRESS": bus}, capture_output=True, timeout=5)


LINK = re.compile(r"(?:https://open\.spotify\.com/(?:intl-[a-z-]+/)?|spotify:)(track|album|playlist|artist|episode|show)[/:]([A-Za-z0-9]{22})(?:[/?#].*)?")


def parse_link(link):
    m = LINK.fullmatch(link.strip())
    return "spotify:%s:%s" % m.groups() if m else None


def watch_token(value=None):
    """Znak bieżącego strażnika; nowe polecenie go zmienia, więc poprzedni strażnik kończy pracę."""
    path = os.path.join(FLAGS, "single")
    if value is not None:
        with open(path, "w") as f:
            f.write(value)
    return read_text(path)


player_process, player_lock = None, threading.Lock()


def play_in_background(uri):
    """Osobny proces: puszcza link, a przy pojedynczym utworze pilnuje jego końca."""
    global player_process
    with player_lock:
        if player_process and player_process.poll() is None:
            player_process.terminate()
            player_process.wait(5)
        player_process = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "--play-watch", uri])


def play(uri):
    """Puszcza link i pilnuje, żeby został: Spotify potrafi po chwili wrócić do poprzedniego utworu albo kolejki."""
    kind, ident = uri.split(":")[1:3]
    one = kind in ("track", "episode")
    watch_token("")
    old = read_now()
    target = old["url"] if one and ident in old["url"] else ""  # ten sam utwór jeszcze raz
    rewind = bool(target)
    tries, began = 0, time.monotonic()
    end = began + 4
    command("OpenUri", "string:" + uri)
    while time.monotonic() < end:
        time.sleep(0.2)
        now = read_now()
        if rewind and now["url"] == target and now["position"] <= time.monotonic() - began + 1:
            rewind = False
        elif rewind and now["url"] == target:  # od początku, a nie od miejsca, w którym stał; aż Spotify posłucha
            command("SetPosition", "objpath:/com/spotify/%s/%s" % (kind, target.rsplit("/", 1)[1]), "int64:0")
        elif not target:
            # Spotify może podać inny identyfikator tego samego nagrania, więc liczy się pierwszy nowy utwór.
            if now["url"] != old["url"]:
                target = now["url"]
        elif now["url"] != target and tries < 3:
            command("OpenUri", "string:" + uri)
            tries, end = tries + 1, time.monotonic() + 4
    if read_now()["state"] == "paused":
        command("Play")


def finish(track):
    """Wstrzymuje i zapamiętuje, który utwór dobiegł końca (oraz na czym stoi teraz Spotify)."""
    command("Pause")
    time.sleep(0.5)
    now = read_now()
    path = os.path.join(FLAGS, "finished")
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump({"track": track, "url": now["url"], "position": now["position"]}, f)
    os.replace(path + ".part", path)


def read_state():
    """Jak read_now, ale odróżnia koniec utworu ("finished") od zwykłej pauzy."""
    now = read_now()
    if now["state"] == "paused":
        try:
            end = json.loads(read_text(os.path.join(FLAGS, "finished")) or "{}")
            if end and end["url"] == now["url"] and abs(end["position"] - now["position"]) < 1:
                return dict(end["track"], state="finished", position=end["track"]["length"], sound=False)
        except (ValueError, KeyError, TypeError):
            pass
    return now


def print_status():
    now = read_state()
    label = {"playing": "Gra", "paused": "Pauza", "finished": "Zakończono", "stopped": "Zatrzymane"}.get(now["state"])
    if not label:
        sys.exit("Błąd: Spotify nie działa (systemctl status spotify-player)")
    print(f"{label}: {now['artist']} - {now['title']}" if now["title"] else f"{label}: (brak utworu)")


def single():
    """Po puszczeniu jednego utworu: wstrzymuje na jego końcu (True). False, gdy ktoś wybrał coś innego."""
    token = secrets.token_hex(8)
    watch_token(token)
    now = read_now()
    track, url, left = now, now["url"], now["length"] - now["position"]
    while now["state"] != "offline" and watch_token() == token:
        if now["url"] != url:
            if left <= 13:  # utwór się skończył (także przy przenikaniu do 12 s), a nie zmienił go człowiek
                finish(track)
                return True
            return False
        track, left = now, now["length"] - now["position"]
        if now["state"] == "playing" and now["length"] and left <= 0.4:
            finish(track)
            return True
        time.sleep(1 if now["state"] != "playing" else min(1, max(0.05, left - 0.4)))
        now = read_now()
    return False


lock, cached, cached_at = threading.Lock(), None, 0.0


def now_playing():
    """Jeden odczyt na sekundę, niezależnie od liczby otwartych stron."""
    global cached, cached_at
    with lock:
        if cached is None or time.monotonic() - cached_at > 1:
            cached, cached_at = read_state(), time.monotonic()
        age = time.monotonic() - cached_at
        return dict(cached, position=cached["position"] + (age if cached["state"] == "playing" else 0))


class Queue:
    """Kolejka utworów z przerwą między nimi. Stany: idle, playing, break."""

    def __init__(self):
        self.lock, self.playing = threading.RLock(), threading.Lock()
        self.run, self.state, self.until, self.hold, self.go = 0, "idle", 0.0, False, False
        try:
            self.items = json.loads(read_text(os.path.join(FLAGS, "queue.json")) or "[]")
        except ValueError:
            self.items = []

    def save(self):
        path = os.path.join(FLAGS, "queue.json")
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump(self.items, f, ensure_ascii=False)
        os.replace(path + ".part", path)

    def view(self):
        with self.lock:
            left = max(0, self.until - time.monotonic()) if self.state == "break" else 0
            return {"state": self.state, "left": left, "hold": self.hold,
                    "items": [{"id": i["id"], "title": i["title"]} for i in self.items]}

    def add(self, uris):
        new = [{"id": secrets.token_hex(4), "uri": u, "title": ""} for u in uris]
        with self.lock:
            self.items += new[:max(0, 500 - len(self.items))]
            self.save()
        threading.Thread(target=self.fill_titles, args=(new,), daemon=True).start()

    def fill_titles(self, new):
        for item in new:
            kind, ident = item["uri"].split(":")[1:]
            url = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(f"https://open.spotify.com/{kind}/{ident}", safe="")
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "spotify-panel"}), timeout=8) as r:
                    title = str(json.loads(r.read(100000)).get("title", ""))[:200]
            except (OSError, ValueError):
                title = ""
            with self.lock:
                item["title"] = title or "Utwór " + ident[:6]
                self.save()

    def remove(self, ident):
        with self.lock:
            self.items = [i for i in self.items if ident and i["id"] != ident]
            self.save()

    def stop(self):
        with self.lock:
            self.run += 1
            self.state, self.hold = "idle", False

    def start(self):
        """Następny utwór od razu: z bezczynności, w trakcie przerwy albo zamiast obecnego."""
        with self.lock:
            if self.state == "break":
                self.go = True
                return
            if self.items:
                self.run += 1
                self.state, self.hold = "playing", False
                threading.Thread(target=self.work, args=(self.run,), daemon=True).start()

    def set_hold(self, on):
        """Zatrzymuje odliczanie; po wznowieniu przerwa liczy się od początku."""
        with self.lock:
            if self.state == "break":
                self.hold, self.until = on, time.monotonic() + gap()

    def work(self, run):
        while True:
            with self.playing:  # poprzedni utwór mógł się jeszcze uruchamiać
                with self.lock:
                    if run != self.run:
                        return
                    if not self.items:
                        self.state = "idle"
                        return
                    item, self.state = self.items.pop(0), "playing"
                    self.save()
                play(item["uri"])
            ended = single() if run == self.run else False
            with self.lock:
                if run != self.run:
                    return
                if not ended or not self.items:  # ktoś wybrał coś innego albo to był ostatni utwór
                    self.state = "idle"
                    return
                self.state, self.hold, self.go, self.until = "break", False, False, time.monotonic() + gap()
            token, began, playing = watch_token(), time.monotonic(), 0
            while True:
                with self.lock:
                    if run != self.run:
                        return
                    if self.go or (not self.hold and time.monotonic() >= self.until):
                        break
                    if self.hold:
                        self.until = time.monotonic() + gap()
                # Po zatrzymaniu Spotify jeszcze chwilę zgłasza "gra", więc liczy się dopiero granie przez ok. sekundę.
                playing = playing + 1 if read_now()["state"] == "playing" else 0
                if playing and time.monotonic() - began < 2:
                    command("Pause")
                    playing = 0
                if watch_token() != token or playing >= 5:  # w przerwie puszczono coś innego
                    with self.lock:
                        if run == self.run:
                            self.state = "idle"
                    return
                time.sleep(0.2)


def gap():
    try:
        return min(600, max(0, int(read_text(os.path.join(FLAGS, "gap")) or 5)))
    except ValueError:
        return 5


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def set_login():
    """Czyta login i hasło z wejścia (dwie linie), żeby nie było ich widać na liście procesów."""
    user, password = sys.stdin.readline().strip(), sys.stdin.readline().rstrip("\r\n")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", user):
        sys.exit("Błąd: login może mieć do 32 znaków: litery bez polskich znaków, cyfry, kropka, _ i -")
    if not 8 <= len(password) <= 200:
        sys.exit("Błąd: hasło musi mieć co najmniej 8 znaków")
    salt = secrets.token_bytes(16)
    path = os.path.join(STATE, "password")
    import shutil
    with open(path + ".part", "w") as f:
        f.write(":".join((user, base64.b64encode(salt).decode(), base64.b64encode(password_hash(password, salt)).decode())))
    shutil.chown(path + ".part", "root", "spotify")
    os.chmod(path + ".part", 0o640)
    os.replace(path + ".part", path)


def account():
    """login, sól, skrót hasła; starszy zapis bez loginu należy do konta admin."""
    parts = read_text(os.path.join(STATE, "password")).strip().split(":")
    return parts if len(parts) == 3 else ["admin", *parts] if len(parts) == 2 else ["", "", ""]


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


sessions, login_lock = {}, threading.Lock()


def login(user, password):
    """Po jednej próbie naraz, a zła trwa sekundę dłużej, więc zgadywanie nie ma sensu."""
    with login_lock:
        name, salt, digest = account()
        good = bool(digest) and hmac.compare_digest(password_hash(password, base64.b64decode(salt)), base64.b64decode(digest))
        if good and hmac.compare_digest(user.encode(), name.encode()):
            now = time.monotonic()
            for old in [k for k, (end, _) in sessions.items() if end < now]:
                sessions.pop(old, None)
            token = secrets.token_urlsafe(32)
            sessions[token] = (now + SESSION_SECONDS, digest)
            return token
        time.sleep(1)
        return None


# Wyjścia analogowe: jeden sygnał, osobne przełączniki gniazd. Głośniki = tył (zielone), słuchawki = przód.
OUTPUTS = {"speakers": ("Głośniki (tył serwera)", True, False),
           "headphones": ("Słuchawki (przód serwera)", False, True),
           "both": ("Głośniki i słuchawki", True, True)}


def amixer(*args):
    m = re.search(r"^SOUND=(\d+),", read_text("/etc/spotify-player.conf"), re.M)
    try:
        return subprocess.run(["/usr/bin/amixer", "-c", m.group(1) if m else "0", *args], env={"LC_ALL": "C"},
                              capture_output=True, text=True, timeout=5).stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def outputs():
    """Pusta lista, gdy karta nie ma osobnych przełączników obu gniazd (np. HDMI)."""
    out = amixer("contents")

    def switch(name):
        m = re.search(r"name='%s'\n.*\n\s*: values=(\w+)" % re.escape(name), out)
        return None if m is None else m.group(1) == "on"

    front, phones = switch("Front Playback Switch"), switch("Headphone Playback Switch")
    if front is None or phones is None:
        return {"output": "", "outputs": []}
    jacks = {"speakers": switch("Line Out Jack"), "headphones": switch("Front Headphone Jack"), "both": None}
    current = next((k for k, (_, f, p) in OUTPUTS.items() if (f, p) == (front, phones)), "")
    return {"output": current, "outputs": [{"id": k, "name": v[0], "plugged": jacks[k]} for k, v in OUTPUTS.items()]}


def apply_output(name):
    _, front, phones = OUTPUTS[name]
    amixer("-q", "sset", "Auto-Mute Mode", "Disabled")  # inaczej karta sama wycisza głośniki po wpięciu słuchawek
    amixer("-q", "sset", "Front", "unmute" if front else "mute")
    amixer("-q", "sset", "Headphone", "unmute" if phones else "mute")


QUALITY = {"lossless": "5", "very_high": "4", "high": "3"}


def quality():
    name = read_text(os.path.join(FLAGS, "quality"))
    return name if name in QUALITY else "auto"


def apply_quality():
    """Wpisuje jakość do ustawień aplikacji Spotify i wyłącza jej samoczynne obniżanie."""
    name = read_text(os.path.join(FLAGS, "quality"))
    if name not in QUALITY and name != "auto":
        return  # nikt nie wybierał w panelu: zostaje to, co ustawiono w aplikacji
    keys = ("audio.play_bitrate_enumeration=", "audio.play_bitrate_non_metered_enumeration=", "audio.allow_downgrade=")
    for path in glob.glob("/home/spotify/.config/spotify/Users/*/prefs"):
        lines = [line for line in read_text(path).splitlines() if not line.startswith(keys)]
        if name in QUALITY:
            lines += [keys[0] + QUALITY[name], keys[1] + QUALITY[name], keys[2] + "false"]
        with open(path + ".part", "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(path + ".part", path)


def restart_spotify():
    """Panel działa jako ten sam użytkownik; po zakończeniu aplikacji systemd uruchamia ją od nowa."""
    subprocess.run(["/usr/bin/pkill", "-TERM", "-x", "-U", str(os.getuid()), "spotify"], timeout=5)


def settings():
    try:
        status = json.loads(read_text(os.path.join(STATE, "update-status.json")) or "{}")
    except ValueError:
        status = {}
    return {"auto": os.path.exists(os.path.join(FLAGS, "auto-update")),
            "waiting": os.path.exists(os.path.join(FLAGS, "update-now")),
            "commit": read_text(os.path.join(STATE, "commit")).strip()[:7],
            "status": status, "quality": quality(), "gap": gap(), **outputs()}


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
        return end > time.monotonic() and digest == account()[2]

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.reply(200, "text/html; charset=utf-8", read_text(PAGE).encode())
        elif path == "/api/now":
            self.json(200, dict(now_playing(), queue=queue.view()))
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
            if not 0 <= size <= 65536:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.json(400, {"error": "Nieprawidłowe dane"})
        if self.path == "/api/login":
            token = login(str(data.get("user", "")).strip()[:32], str(data.get("password", ""))[:200])
            if not token:
                return self.json(403, {"error": "Zły login lub hasło"})
            return self.json(200, settings(), f"panel={token}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Strict")
        if not self.logged_in():
            return self.json(401, {"error": "Zaloguj się"})
        if self.path == "/api/logout":
            sessions.pop(self.token(), None)
            return self.json(200, {}, "panel=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")
        if self.path == "/api/settings" and isinstance(data.get("auto"), bool):
            set_flag("auto-update", data["auto"])
            return self.json(200, settings())
        if self.path == "/api/settings" and data.get("output") in list(OUTPUTS):
            with open(os.path.join(FLAGS, "output"), "w") as f:
                f.write(data["output"])
            apply_output(data["output"])
            return self.json(200, settings())
        if self.path == "/api/settings" and data.get("quality") in ["auto", *QUALITY]:
            if data["quality"] != quality():
                with open(os.path.join(FLAGS, "quality"), "w") as f:
                    f.write(data["quality"])
                restart_spotify()
            return self.json(200, settings())
        if self.path == "/api/play" and isinstance(data.get("link"), str):
            uri = parse_link(data["link"])
            if not uri:
                return self.json(400, {"error": "To nie jest link do Spotify. W Spotify wybierz Udostępnij → Kopiuj link."})
            queue.stop()
            play_in_background(uri)
            return self.json(200, {})
        if self.path == "/api/queue":
            action = data.get("action")
            if action == "add":
                words = str(data.get("links", "")).split()
                uris = [parse_link(w) for w in words]
                if not uris or not all(u and u.split(":")[1] in ("track", "episode") for u in uris):
                    return self.json(400, {"error": "Do kolejki dodasz linki do utworów. Z playlisty: zaznacz w Spotify "
                                                    "wszystkie utwory, skopiuj je i wklej tutaj."})
                queue.add(uris)
            elif action == "start":
                queue.start()
            elif action == "hold":
                queue.set_hold(data.get("on") is True)
            elif action == "remove":
                queue.remove(str(data.get("id", "")))
            elif action == "clear":
                queue.remove("")
            else:
                return self.json(400, {"error": "Nieznane polecenie"})
            return self.json(200, {})
        if self.path == "/api/settings" and type(data.get("gap")) is int and 0 <= data["gap"] <= 600:
            with open(os.path.join(FLAGS, "gap"), "w") as f:
                f.write(str(data["gap"]))
            return self.json(200, settings())
        if self.path == "/api/pause":
            command("Pause")
            return self.json(200, {})
        if self.path == "/api/resume":
            now = read_state()
            if now["state"] == "finished" and parse_link(now["url"]):  # po końcu utworu: jeszcze raz od początku
                play_in_background(parse_link(now["url"]))
            else:
                command("Play")
            return self.json(200, {})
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
    if sys.argv[1:] == ["--set-login"]:
        set_login()
    elif sys.argv[1:2] == ["--play-watch"] and len(sys.argv) == 3:
        play(sys.argv[2])
        if sys.argv[2].split(":")[1] in ("track", "episode"):
            single()
    elif sys.argv[1:] == ["--status"]:
        print_status()
    elif sys.argv[1:] == ["--single"]:
        single()
    elif sys.argv[1:2] == ["--play"] and len(sys.argv) == 3:
        play(sys.argv[2])
    elif sys.argv[1:] == ["--apply-quality"]:  # przed startem Spotify, bo działająca aplikacja nadpisuje swój plik
        apply_quality()
    elif sys.argv[1:] == ["--apply-output"]:  # po starcie dźwięku, bo alsactl przywraca domyślne przełączniki
        if read_text(os.path.join(FLAGS, "output")) in OUTPUTS:
            apply_output(read_text(os.path.join(FLAGS, "output")))
    else:
        queue = Queue()
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
