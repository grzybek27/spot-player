#!/usr/bin/python3 -I
"""Panel "co teraz gra" i ustawienia aktualizacji. Dane z aplikacji Spotify przez MPRIS."""
import array, base64, datetime, glob, hashlib, hmac, json, math, os, random, re, secrets, shutil, socket, subprocess, sys, threading, time, urllib.request
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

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


def read_now(more=None):
    """Co gra. Do słownika more dopisuje resztę tego, co podaje Spotify (dla player status)."""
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
    if more is not None:
        for key in ("LoopStatus", "Shuffle", "Volume", "CanGoNext", "CanGoPrevious", "CanSeek",
                    "xesam:albumArtist", "xesam:autoRating", "xesam:discNumber", "xesam:trackNumber"):
            m = re.search(r'string "%s"\s+variant\s+(?:boolean|double|u?int32) (\S+)' % re.escape(key), out)
            more[key] = m.group(1) if m else text(key)
    return now


def command(name, *args):
    bus = bus_address()
    if bus:
        subprocess.run(["/usr/bin/dbus-send", "--session", "--print-reply", "--reply-timeout=3000",
                        "--dest=org.mpris.MediaPlayer2.spotify", "/org/mpris/MediaPlayer2",
                        "org.mpris.MediaPlayer2.Player." + name, *args],
                       env={"DBUS_SESSION_BUS_ADDRESS": bus}, capture_output=True, timeout=5)


LINK = re.compile(r"(?:https://open\.spotify\.com/(?:intl-[a-z-]+/)?|spotify:)(track|album|playlist|artist|episode|show)[/:]([A-Za-z0-9]{22})(?:[/?#].*)?")

LIST_LIMIT, QUEUE_SHOWN = 100, 200


def parse_link(link):
    m = LINK.fullmatch(link.strip())
    return "spotify:%s:%s" % m.groups() if m else None


def embed_page(uri):
    """Dane z publicznej strony utworu, playlisty albo albumu."""
    request = urllib.request.Request("https://open.spotify.com/embed/%s/%s" % tuple(uri.split(":")[1:]),
                                     headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=10) as r:
        page = r.read(5000000).decode("utf-8", "replace")
    data = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    return json.loads(data[1])["props"]["pageProps"]["state"]["data"]["entity"]


def track_info(uri):
    """(tytuł, sekundy) jednego utworu; pusty tytuł i 0, gdy nieznane."""
    try:
        page = embed_page(uri)
        artists = ", ".join(a["name"] for a in page.get("artists") or []) or page.get("subtitle")
        return " – ".join(str(v) for v in (page.get("title"), artists) if v)[:200], (page.get("duration") or 0) / 1000
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "", 0


def track_list(uri):
    """Utwory z playlisty albo albumu: (lista (uri, tytuł, sekundy), ile pominięto, czy lista może być ucięta).

    Publiczna strona Spotify podaje najwyżej LIST_LIMIT utworów. Prywatnych playlist nie pokazuje wcale (None).
    """
    try:
        rows = embed_page(uri)["trackList"]
        found = []
        for row in rows:
            link = parse_link(str(row.get("uri", "")))
            if link and link.split(":")[1] in ("track", "episode") and row.get("isPlayable", True):
                name = " – ".join(str(row[k]).replace("\xa0", " ") for k in ("title", "subtitle") if row.get(k))
                found.append((link, name[:200], (row.get("duration") or 0) / 1000))
        return found, len(rows) - len(found), len(rows) >= LIST_LIMIT
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None



def track_total(uri):
    """Pełna liczba utworów publicznej playlisty; 0, gdy nieznana."""
    try:
        request = urllib.request.Request("https://open.spotify.com/%s/%s" % tuple(uri.split(":")[1:]), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=10) as r:
            m = re.search(r'<meta name="music:song_count" content="(\d+)"', r.read(5000000).decode("utf-8", "replace"))
        return int(m.group(1)) if m else 0
    except (OSError, ValueError):
        return 0


SCREEN = {"DISPLAY": ":7", "HOME": "/home/spotify", "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}
screen_lock = threading.Lock()


def on_screen(*args, text=None):
    """Polecenie na wirtualnym ekranie aplikacji; wynik tylko z xdotool search i xclip -o."""
    try:
        read = args[0] == "xdotool" and args[1] == "search" or "-o" in args
        done = subprocess.run(args, env={**SCREEN, "DBUS_SESSION_BUS_ADDRESS": bus_address() or ""}, input=text, text=True, errors="replace", timeout=8,
                              stdout=subprocess.PIPE if read else subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return done.stdout or ""
    except (subprocess.SubprocessError, OSError):
        return ""


def open_page(uri):
    """Otwiera stronę w działającej aplikacji, nie ruszając odtwarzania. Aplikacja wpuszcza tylko polecenia
    spod tej samej nazwy komputera, stąd --as-player."""
    on_screen("unshare", "--user", "--map-current-user", "--keep-caps", "--uts",
              sys.executable, "-I", os.path.abspath(__file__), "--as-player", uri)


def copy_links():
    """Zaznacza wszystko na otwartej stronie i kopiuje: linki do wszystkich utworów playlisty, po kolei."""
    window = on_screen("xdotool", "search", "--onlyvisible", "--class", "spotify").split()
    if not window:
        return []
    on_screen("xclip", "-selection", "clipboard", text="-")
    on_screen("xdotool", "windowfocus", window[-1], "key", "ctrl+a")
    time.sleep(0.5)
    on_screen("xdotool", "key", "ctrl+c")
    time.sleep(0.7)
    links = [parse_link(w) for w in on_screen("xclip", "-o", "-selection", "clipboard").split()]
    return [u for u in links if u and u.split(":")[1] in ("track", "episode")]


def copy_list(uri, total):
    """Pełna lista utworów skopiowana z aplikacji Spotify; działa też dla playlist prywatnych tego konta."""
    with screen_lock:
        if not bus_address():
            return []
        open_page("spotify:search")  # najpierw pusta strona, żeby nie skopiować poprzedniej playlisty
        end = time.monotonic() + 8
        while copy_links():
            if time.monotonic() > end:
                return []
        open_page(uri)
        began, before, same = time.monotonic(), [], 0
        while time.monotonic() < began + (25 if before else 15):
            links = copy_links()
            same = same + 1 if links and links == before else 0
            before = links
            if same and (total and len(links) >= total or same >= 4):  # bez znanej długości: aż przestanie rosnąć
                break
        open_page("spotify:search")
        return before


def whole_list(uri):
    """Jak track_list, ale bez limitu: dłuższe i prywatne playlisty czyta z aplikacji."""
    known = track_list(uri)
    if known and not known[2]:
        return known
    total = track_total(uri) if known else 0
    if known and total == len(known[0]) + known[1]:
        return known[0], known[1], False
    links = copy_list(uri, total)
    if not links or known and len(links) <= len(known[0]):
        return known
    names = {}
    if known and not known[1] and len(links) == total:  # ta sama kolejność, więc tytuły pasują po numerze
        names = {n: track[1:] for n, track in enumerate(known[0])}
    return [(u, *names.get(n, ("", 0))) for n, u in enumerate(links)], max(0, total - len(links)), False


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


def restart():
    """Bieżący utwór od początku; strażnik, kolejka i playlista działają dalej. False, gdy nie ma czego puścić."""
    now = read_now()
    uri = parse_link(now["url"])
    if not uri:
        return False
    began = time.monotonic()
    if now["state"] != "playing":
        command("Play")
    while time.monotonic() < began + 4:
        command("SetPosition", "objpath:/com/spotify/%s/%s" % tuple(uri.split(":")[1:]), "int64:0")
        time.sleep(0.3)
        now = read_now()
        if parse_link(now["url"]) != uri or now["position"] <= time.monotonic() - began + 1:
            break
    return True


def finish(track):
    """Wstrzymuje i zapamiętuje, który utwór dobiegł końca (oraz na czym stoi teraz Spotify)."""
    command("Pause")
    time.sleep(0.5)
    now = read_now()
    path = os.path.join(FLAGS, "finished")
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump({"track": track, "url": now["url"], "position": now["position"]}, f)
    os.replace(path + ".part", path)


def read_state(more=None):
    """Jak read_now, ale odróżnia koniec utworu ("finished") od zwykłej pauzy."""
    now = read_now(more)
    if now["state"] == "paused":
        try:
            end = json.loads(read_text(os.path.join(FLAGS, "finished")) or "{}")
            if end and end["url"] == now["url"] and abs(end["position"] - now["position"]) < 1:
                return dict(end["track"], state="finished", position=end["track"]["length"], sound=False)
        except (ValueError, KeyError, TypeError):
            pass
    return now


def clock(seconds):
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02}:{rest % 60:02}" if hours else f"{rest // 60}:{rest % 60:02}"


def ago(seconds):
    minutes = int(seconds) // 60
    days, hours = minutes // 1440, minutes % 1440 // 60
    return f"{days} d {hours} h" if days else f"{hours} h {minutes % 60} min" if hours else f"{minutes} min"


def output_of(*args):
    try:
        return subprocess.run(args, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}, capture_output=True,
                              text=True, errors="replace", timeout=5).stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def section(name, rows):
    """Wypisuje niepuste wiersze; bez znaków sterujących, bo tytuły pochodzą z zewnątrz."""
    rows = [(k, re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(v))) for k, v in rows if v not in ("", None)]
    if rows:
        print(f"\n{name}")
        for key, value in rows:
            print(f"  {key + ':':<21}{value}")


def status_track(now, more):
    if not now["title"]:
        return
    length, position = now["length"], min(now["position"], now["length"] or now["position"])
    time_row = clock(position)
    if length:
        time_row += f" z {clock(length)} ({position / length:.0%}), zostało {clock(length - position)}"
    rating = more.get("xesam:autoRating")
    section("Utwór", [
        ("Tytuł", now["title"]), ("Wykonawca", now["artist"]), ("Album", now["album"]),
        ("Wykonawca albumu", more.get("xesam:albumArtist")),
        ("Numer na płycie", more.get("xesam:trackNumber")), ("Płyta", more.get("xesam:discNumber")),
        ("Popularność", f"{float(rating):.0%}" if rating else ""), ("Czas", time_row),
        ("Link", now["url"]), ("URI", parse_link(now["url"]) or ""), ("Okładka", now["cover"])])


def status_playback(now, more):
    yes = {"true": "tak", "false": "nie"}
    where = ""
    if now["state"] == "playing":
        where = "karta serwera" if now["sound"] else "inne urządzenie (np. telefon), karta serwera nic nie odbiera"
    volume = more.get("Volume")
    section("Odtwarzanie", [
        ("Nazwa w Spotify", player_name() or socket.gethostname()), ("Gra na", where), ("Losowo", yes.get(more.get("Shuffle"))),
        ("Powtarzanie", {"None": "wyłączone", "Track": "utwór", "Playlist": "cała lista"}.get(more.get("LoopStatus"))),
        ("Głośność w Spotify", f"{float(volume):.0%}" if volume else ""),
        ("Można: następny", yes.get(more.get("CanGoNext"))), ("Można: poprzedni", yes.get(more.get("CanGoPrevious"))),
        ("Można: przewijać", yes.get(more.get("CanSeek")))])


def panel_state():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/now", timeout=5) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


DAYS = ("pn", "wt", "śr", "czw", "pt", "sob", "nd")


def status_plan(state):
    if not state:
        return
    def when(at):
        return f"{clock_work.local(at):%Y-%m-%d %H:%M}" if at else ""
    rows = [("Teraz można grać", "tak" if state["allowed"] else "nie, dopiero od " + when(state["opens"]))]
    if clock_work.data["hours_on"]:
        rows += [("Godziny grania", f"{', '.join(DAYS[d] for d in r['days'])}: {r['from']}-{r['to']}") for r in clock_work.data["hours"]]
    rows += [("Stop", when(state["stop_at"])), ("Stop po utworze", "tak" if state["stop_after"] else "")]
    rows += [("Start kolejki", f"{when(p['next']) or p['time']}, utworów: {p['count']}"
              + (f", co tydzień: {', '.join(DAYS[d] for d in p['days'])}" if p["days"] else "")
              + (f", nie ruszył ({p['missed']})" if p["missed"] else "")) for p in state["plans"]]
    section("Plan", rows)


def status_queue(state):
    rows = [("Przerwa", f"{gap()} s, " + ("po każdym utworze" if breaks() else "tylko w kolejce"))]
    try:
        q = state["queue"]
        state = {"idle": "nie gra", "playing": "gra", "break": "przerwa"}[q["state"]]
        if q["state"] == "break":
            state += ", czeka na wznowienie" if q["hold"] else f", następny za {clock(q['left'] + 0.99)}"
        rows = [("Stan", state), ("Utworów", q["total"])] + rows
        if q["time_left"]:
            end = clock_work.local(q["ends_at"] or time.time() + q["time_left"])
            rows.insert(2, ("Czas próby", f"{clock(q['time_left'])} z przerwami, " + ("koniec ok." if q["ends_at"] else "przy starcie teraz koniec ok.")
                            + f" {end:%H:%M}" + (f", bez utworów o nieznanym czasie: {q['unknown']}" if q["unknown"] else "")))
        if q["starts_at"]:
            rows.insert(1, ("Następny start", f"{clock_work.local(q['starts_at']):%H:%M:%S}"))
        rows.append(("Sygnał", "3, 2 i 1 s przed startem" if signal_on() else "wyłączony"))
        rows += [(f"{n}.", i["title"] or "(bez tytułu)") for n, i in enumerate(q["items"][:5], 1)]
        if q["total"] > 5:
            rows.append(("...", f"i jeszcze {q['total'] - 5}"))
    except (OSError, ValueError, KeyError, TypeError):
        rows.insert(0, ("Stan", "nieznany, panel nie odpowiada"))
    section("Kolejka", rows)


def status_sound():
    m = re.search(r"^SOUND=(\d+),(\d+)", read_text("/etc/spotify-player.conf"), re.M)
    card, device = m.groups() if m else ("0", "0")
    name = re.search(r"^ *%s \[.*?\]: \S+ - (.+)$" % card, read_text("/proc/asound/cards"), re.M)
    pcm = f"/proc/asound/card{card}/pcm{device}p/sub0/"
    params = dict(re.findall(r"^(\w+): (\S+)", read_text(pcm + "hw_params"), re.M))
    running = read_text(pcm + "status").startswith("state: RUNNING")
    now = outputs()
    rows = [("Karta", f"{name.group(1) if name else 'nie znaleziono'} ({card},{device})"),
            ("Stan karty", "odbiera dźwięk" if running else "bezczynna")]
    if params.get("rate"):
        rows.append(("Format", f"{params.get('format')}, {int(params['rate']) / 1000:g} kHz, kanały: {params.get('channels')}"))
    rows.append(("Wyjście", OUTPUTS[now["output"]][0] if now["output"] else ""))
    for jack in now["outputs"]:
        if jack["plugged"] is not None:
            rows.append(("Gniazdo z tyłu" if jack["id"] == "speakers" else "Gniazdo z przodu",
                         "coś podłączone" if jack["plugged"] else "nic nie wykryto"))
    for control, label in (("Master", "Głośność główna"), ("Front", "Głośność z tyłu"), ("Headphone", "Głośność z przodu")):
        m = re.search(r"\[(\d+%)\].*\[(on|off)\]", amixer("sget", control))
        rows.append((label, m.group(1) + (" (wyciszone)" if m.group(2) == "off" else "") if m else ""))
    rows.append(("Przenikanie", "włączone" if CROSSFADE + b"\x01" in user_settings() else "wyłączone"))
    rows.append(("Ustawiona jakość", {"lossless": "bezstratna", "very_high": "bardzo wysoka", "high": "wysoka",
                                      "auto": "automatyczna"}[quality()]))
    section("Dźwięk", rows)


def status_system():
    services = {"spotify-player": "Spotify", "spotify-sound": "Dźwięk", "spotify-screen": "Ekran", "spotify-panel": "Panel"}
    rows = []
    for block in output_of("systemctl", "show", "-p", "Id,ActiveState,ActiveEnterTimestampMonotonic,MemoryCurrent",
                           *services).split("\n\n"):
        unit = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        label = services.get(unit.get("Id", "").removesuffix(".service"))
        if not label:
            continue
        value = "nie działa"
        if unit.get("ActiveState") == "active":
            value = "działa od " + ago(time.monotonic() - int(unit.get("ActiveEnterTimestampMonotonic") or 0) / 1e6)
            if unit.get("MemoryCurrent", "").isdigit():
                value += f", pamięć {int(unit['MemoryCurrent']) // 1048576} MB"
        rows.append(("Usługa " + label, value))
    version = re.sub(r"^\d+:|\.g[0-9a-f]+$", "", output_of("dpkg-query", "-W", "-f=${Version}", "spotify-client"))
    conf, address = settings(), output_of("hostname", "-I").split()
    disk, status = shutil.disk_usage("/"), conf["status"]
    last = status.get("message", "")
    if last and isinstance(status.get("at"), (int, float)):
        last += time.strftime(" (%Y-%m-%d %H:%M)", time.localtime(status["at"] / 1000 if status["at"] > 1e11 else status["at"]))
    section("System", rows + [
        ("Wersja Spotify", version), ("Wersja kontenera", conf["commit"]),
        ("Aktualizacje", "automatyczne" if conf["auto"] else "ręczne"), ("Ostatnia aktualizacja", last),
        ("Panel", f"http://{address[0]}:{PORT}" if address else ""),
        ("Hasło do panelu", "ustawione" if os.path.exists(os.path.join(STATE, "password")) else "brak, ustaw: player password"),
        ("Wolne miejsce", f"{disk.free / 1e9:.1f} z {disk.total / 1e9:.1f} GB")])


def print_status(full=False):
    more = {}
    now = read_state(more)
    if full:
        labels = {"playing": "Gra", "paused": "Pauza", "finished": "Zakończono", "stopped": "Nic nie gra"}
        name = " - ".join(x for x in (now["artist"], now["title"]) if x)
        head = labels.get(now["state"], "Spotify nie działa (systemctl status spotify-player)")
        print(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", f"{head}: {name}" if name else head))
        status_track(now, more)
        if now["state"] != "offline":
            status_playback(now, more)
        state = panel_state()
        status_queue(state)
        status_plan(state)
        status_sound()
        status_system()
        sys.exit(1 if now["state"] == "offline" else 0)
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


def incomplete(item):
    return not item["title"] or item.get("length") is None


def playtime(items):
    """(sekundy z przerwami pomiędzy, ile utworów ma nieznany czas)"""
    return (sum(i.get("length") or 0 for i in items) + gap() * max(0, len(items) - 1), sum(not i.get("length") for i in items))


class Queue:
    """Kolejka utworów z przerwą między nimi. Stany: idle, playing, break."""

    def __init__(self):
        self.lock, self.playing = threading.RLock(), threading.Lock()
        self.run, self.state, self.until, self.hold, self.go = 0, "idle", 0.0, False, False
        self.last, self.again, self.stop_after = None, False, False
        self.outside = False  # przerwa po utworze spoza kolejki
        try:
            self.items = json.loads(read_text(os.path.join(FLAGS, "queue.json")) or "[]")
        except ValueError:
            self.items = []
        self.name_items()

    def running(self):
        return self.state == "playing" or self.state == "break" and not self.outside

    def time_left(self, now):
        """Ile potrwa reszta próby: bieżący utwór, przerwy i cała kolejka. Druga liczba: utwory o nieznanym czasie."""
        with self.lock:
            total, unknown = playtime(self.items)
            if self.state == "playing":
                total += max(0, now["length"] - now["position"]) + (gap() if self.items else 0)
            elif self.running():
                total += gap() if self.hold else max(0, self.until - time.monotonic())
            return total, unknown

    def save(self):
        path = os.path.join(FLAGS, "queue.json")
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump(self.items, f, ensure_ascii=False)
        os.replace(path + ".part", path)

    def view(self):
        with self.lock:
            left = max(0, self.until - time.monotonic()) if self.state == "break" else 0
            start = time.time() + left if self.state == "break" and not self.hold else None
            return {"state": self.state, "left": left, "hold": self.hold, "starts_at": start,
                    "signal_at": start - 3 if start and signal_on() else None,
                    "total": len(self.items),
                    "items": [{"id": i["id"], "title": i["title"]} for i in self.items[:QUEUE_SHOWN]]}

    def add(self, tracks):
        """Dopisuje trójki (uri, tytuł, sekundy). Brakujące tytuły i czasy dociąga w tle."""
        new = [{"id": secrets.token_hex(4), "uri": u, "title": t, "length": s or None} for u, t, s in tracks]
        with self.lock:
            self.items += new
            self.save()
        self.name_items()

    def name_items(self):
        with self.lock:
            if getattr(self, "naming", False) or not any(map(incomplete, self.items)):
                return
            self.naming = True
        threading.Thread(target=self.fill_titles, daemon=True).start()

    def fill_titles(self):
        """Tytuły i czasy po kolei od początku kolejki, więc najbliższe utwory mają je najwcześniej."""
        while True:
            with self.lock:
                item = next(filter(incomplete, self.items), None)
                if not item:
                    self.naming = False
                    self.save()
                    return
            title, length = track_info(item["uri"])
            with self.lock:
                item["title"] = item["title"] or title or "Utwór " + item["uri"].split(":")[2][:6]
                item["length"] = length  # 0: Spotify nie podało, więc drugi raz nie pytamy

    def remove(self, ident):
        with self.lock:
            self.items = [i for i in self.items if ident and i["id"] != ident]
            self.save()

    def move(self, ident, to):
        with self.lock:
            item = next((i for i in self.items if i["id"] == ident), None)
            if item:
                self.items.remove(item)
                self.items.insert(min(len(self.items), max(0, to)), item)
                self.save()

    def shuffle(self):
        with self.lock:
            random.shuffle(self.items)
            self.save()

    def put_first(self, items):
        with self.lock:
            self.items[:0] = [dict(i, id=secrets.token_hex(4)) for i in items]
            self.save()
        self.name_items()

    def take_all(self):
        with self.lock:
            items, self.items = self.items, []
            self.save()
            return items

    def start_at(self, when):
        """Odlicza do podanej chwili (czas zegarowy) i wtedy zaczyna grać."""
        with self.lock:
            if self.state != "idle" or not self.items:
                return
            self.run += 1
            self.state, self.hold, self.go, self.last, self.outside = "break", False, False, None, False
            self.until = time.monotonic() + when - time.time()
            threading.Thread(target=lambda run=self.run: self.wait(run) and self.work(run), daemon=True).start()

    def stop(self):
        with self.lock:
            self.run += 1
            self.state, self.hold, self.stop_after = "idle", False, False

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

    def repeat(self):
        """W przerwie: ostatni utwór jeszcze raz, a potem kolejka idzie dalej."""
        with self.lock:
            if self.state != "break":
                return False
            if not self.last:  # przerwa poza kolejką
                self.again = self.go = True
                return True
            if not self.go:
                self.items.insert(0, self.last)
                self.go = True
            return True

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
                    self.last = item
                    self.save()
                play(item["uri"])
            ended = single() if run == self.run else False
            with self.lock:
                if run != self.run:
                    return
                if not ended or not self.items or self.stop_after:  # wybrano coś innego, ostatni utwór albo prośba o stop
                    self.stop_after = False
                    self.state = "idle"
                    return
                self.state, self.hold, self.go, self.until, self.outside = "break", False, False, time.monotonic() + gap(), False
            if not self.wait(run):
                return

    def wait(self, run):
        """Czeka do końca przerwy. False, gdy w tym czasie puszczono coś innego."""
        beeps = Beeps()
        try:
            return self.wait_loop(run, beeps)
        finally:
            beeps.stop()

    def wait_loop(self, run, beeps):
        token, began, playing = watch_token(), time.monotonic(), 0
        while True:
            with self.lock:
                if run != self.run:
                    return False
                if self.go or (not self.hold and time.monotonic() >= self.until):
                    return True
                if self.hold:
                    self.until = time.monotonic() + gap()
                left = self.until - time.monotonic()
            beeps.follow(left if not self.hold else 99)
            # Po zatrzymaniu Spotify jeszcze chwilę zgłasza "gra", więc liczy się dopiero granie przez ok. sekundę.
            playing = playing + 1 if read_now()["state"] == "playing" else 0
            if playing and time.monotonic() - began < 2:
                command("Pause")
                playing = 0
            if watch_token() != token or playing >= 5:  # w przerwie puszczono coś innego
                with self.lock:
                    if run == self.run:
                        self.state = "idle"
                return False
            time.sleep(min(0.2, max(0.02, self.until - time.monotonic())))

    def follow(self):
        """Przerwy także poza kolejką: gdy muzykę puszczono z telefonu albo playlistę przez Play."""
        last, left, pause = None, 0, 1
        while True:
            time.sleep(pause)
            pause = 1
            try:
                if self.state != "idle" or not self.stop_after and (not gap() or not breaks()):
                    last = None
                    continue
                now = read_now()
                here = now["state"] == "playing" and now["sound"]  # tylko muzyka z tego serwera
                now_left = now["length"] - now["position"]
                ended = here and now["length"] and now_left <= 0.4
                if last and here and now["url"] != last["url"]:
                    ended = left <= 13  # koniec, także przy przenikaniu do 12 s, a nie zmiana w środku utworu
                    last = last if ended else now
                if ended and self.stop_after:
                    self.stop_after = False
                    finish(last or now)
                    last = None
                    continue
                if ended and not single_running():
                    self.between(last or now)
                    last = None
                    continue
                last, left = (now, now_left) if here else (None, 0)
                if here:
                    pause = min(1, max(0.05, now_left - 0.4))
            except (subprocess.SubprocessError, OSError):
                last = None

    def between(self, track):
        with self.lock:
            if self.state != "idle":
                return
            self.run += 1
            run = self.run
            self.state, self.hold, self.go, self.until = "break", False, False, time.monotonic() + gap()
            self.last, self.again, self.outside = None, False, True
        command("Pause")
        if not self.wait(run):
            return
        more = {}
        now = read_now(more)
        with self.lock:
            if run != self.run:
                return
            self.state = "idle"
        same = now["url"] == track["url"]
        if same and not self.again and more.get("LoopStatus") != "Track":
            command("Next")
        elif self.again and not same:
            command("Previous")
            command("Play")
        else:
            restart()


class Beeps:
    """Trzy krótkie sygnały w głośnikach: 3, 2 i 1 sekundę przed startem."""
    RATE, LENGTH = 22050, 4  # sekunda ciszy na obudzenie karty, potem sygnały w 1., 2. i 3. sekundzie
    sound = b""

    def __init__(self):
        self.process = None

    def follow(self, left):
        """left: ile sekund do startu. Wołane co chwilę w czasie przerwy."""
        if left > self.LENGTH:
            self.stop()
        elif self.process is None and left > 0.5 and signal_on():
            if not Beeps.sound:
                Beeps.sound = array.array("h", (
                    int(9000 * math.sin(2 * math.pi * 880 * n / self.RATE)) if n >= self.RATE and n % self.RATE < self.RATE * 0.12 else 0
                    for n in range(self.RATE * self.LENGTH))).tobytes()
            try:
                self.process = subprocess.Popen(
                    ["/usr/bin/pacat", "--playback", "--format=s16le", "--channels=1", f"--rate={self.RATE}", "--latency-msec=60"],
                    env={"HOME": "/home/spotify", "PULSE_SERVER": "unix:/run/spotify-sound/native"},
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                data = Beeps.sound[int((self.LENGTH - left) * self.RATE) * 2:]
                threading.Thread(target=self.feed, args=(self.process, data), daemon=True).start()
            except OSError:
                pass

    @staticmethod
    def feed(process, data):
        try:
            process.communicate(data)
        except (OSError, ValueError):
            pass

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
        self.process = None


def signal_on():
    return os.path.exists(os.path.join(FLAGS, "signal"))


class Clock:
    """Godziny grania, zaplanowane starty kolejki, stop o godzinie i historia."""
    LEAD = 10  # tyle sekund przed zaplanowanym startem zaczyna się odliczanie

    def __init__(self):
        self.lock = threading.RLock()
        self.data = {"tz": "", "hours_on": False, "hours": [], "plans": [], "stop": 0}
        self.next, self.current, self.since, self.logged = {}, "", 0.0, False
        self.data.update(self.read("schedule.json", {}))
        self.history = self.read("history.json", [])

    @staticmethod
    def read(name, empty):
        try:
            value = json.loads(read_text(os.path.join(FLAGS, name)) or "null")
        except ValueError:
            value = None
        return value if isinstance(value, type(empty)) else empty

    def write(self, name, value):
        path = os.path.join(FLAGS, name)
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False)
        os.replace(path + ".part", path)

    def save(self):
        self.write("schedule.json", self.data)

    def set_zone(self, name):
        """Strefa z przeglądarki, bo zegar kontenera zwykle chodzi w UTC."""
        try:
            ZoneInfo(str(name))
            self.data["tz"] = str(name)
        except (ValueError, KeyError, OSError):
            pass

    def local(self, at=None):
        zone = ZoneInfo(self.data["tz"]) if self.data["tz"] else None
        return datetime.datetime.fromtimestamp(time.time() if at is None else at, zone).astimezone(zone)

    def moment(self, day, clock_time):
        hours, minutes = map(int, clock_time.split(":"))
        return datetime.datetime(day.year, day.month, day.day, hours, minutes, tzinfo=self.local().tzinfo).timestamp()

    def upcoming(self, clock_time, days=(), after=None):
        """Najbliższa chwila o tej godzinie w podanych dniach tygodnia (0 = poniedziałek; brak = dowolny)."""
        after = time.time() if after is None else after
        for n in range(9):
            day = self.local(after).date() + datetime.timedelta(days=n)
            if (not days or day.weekday() in days) and self.moment(day, clock_time) > after:
                return self.moment(day, clock_time)
        return None

    def allowed(self, at=None):
        with self.lock:
            if not self.data["hours_on"]:
                return True
            now = self.local(at)
            text, day = now.strftime("%H:%M"), now.weekday()
            for rule in self.data["hours"]:
                start, end, days = rule["from"], rule["to"], rule["days"]
                if start < end:
                    if day in days and start <= text < end:
                        return True
                elif day in days and text >= start or (day - 1) % 7 in days and text < end:  # przez północ
                    return True
            return False

    def opens(self):
        with self.lock:
            return min((t for t in (self.upcoming(r["from"], r["days"]) for r in self.data["hours"]) if t), default=None)

    def closed_text(self):
        opens = self.opens()
        return "Teraz są godziny bez muzyki" + (f", do {self.local(opens):%H:%M}." if opens else ".") + " Zmienisz je w Ustawieniach."

    def view(self):
        with self.lock:
            allowed = self.allowed()
            plans = [{"id": p["id"], "time": p["time"], "days": p["days"], "count": len(p["items"]), "missed": p.get("missed", ""),
                      "length": playtime(p["items"])[0], "unknown": playtime(p["items"])[1],
                      "next": None if p.get("missed") else self.next_run(p)} for p in self.data["plans"]]
            return {"time": time.time(), "allowed": allowed, "opens": None if allowed else self.opens(),
                    "stop_at": self.data["stop"] or None, "stop_after": queue.stop_after, "plans": plans}

    def next_run(self, plan):
        if plan["id"] not in self.next:
            self.next[plan["id"]] = self.upcoming(plan["time"], plan["days"]) if plan["days"] else plan["at"]
        return self.next[plan["id"]]

    def set_hours(self, on, rules):
        with self.lock:
            self.data.update(hours_on=on, hours=rules)
            self.save()

    def set_stop(self, clock_time):
        with self.lock:
            self.data["stop"] = self.upcoming(clock_time) if clock_time else 0
            self.save()

    def add_plan(self, clock_time, days):
        """Przenosi całą kolejkę do planu; zwraca liczbę utworów."""
        with self.lock:
            items = queue.take_all()
            if items:
                self.data["plans"].append({"id": secrets.token_hex(4), "time": clock_time, "days": days, "items": items,
                                           "at": self.upcoming(clock_time)})
                self.save()
            return len(items)

    def drop_plan(self, ident, back):
        with self.lock:
            plan = next((p for p in self.data["plans"] if p["id"] == ident), None)
            if plan:
                self.data["plans"].remove(plan)
                self.save()
                if back:
                    queue.add([(i["uri"], i["title"], i.get("length")) for i in plan["items"]])

    def run_plans(self, playing):
        now = time.time()
        for plan in list(self.data["plans"]):
            if plan.get("missed"):
                continue
            at = self.next_run(plan)
            if at is None or now < at - (0 if playing else self.LEAD):
                continue
            late, closed = now > at + 120, not self.allowed(at)
            self.next.pop(plan["id"], None)
            if plan["days"]:
                self.next[plan["id"]] = self.upcoming(plan["time"], plan["days"], at + 1)
            elif late or closed:
                plan["missed"] = "były wtedy godziny bez muzyki" if closed else "kontener był wtedy wyłączony"
            else:
                self.data["plans"].remove(plan)
            self.save()
            if late or closed:
                continue
            queue.put_first(plan["items"])
            if queue.state == "idle":  # grająca kolejka przejdzie do planu po bieżącym utworze
                if playing or now >= at:
                    queue.start()
                else:
                    queue.start_at(at)

    def remember(self, now):
        """Do historii trafia utwór, który grał przez ten serwer co najmniej 10 sekund."""
        if now["state"] != "playing" or not now["sound"] or not now["url"]:
            return
        if now["url"] != self.current:
            self.current, self.since, self.logged = now["url"], time.monotonic(), False
        elif not self.logged and time.monotonic() - self.since >= 10:
            self.logged = True
            self.history = [{"at": time.time() - 10, "title": now["title"], "artist": now["artist"], "url": now["url"]}, *self.history][:200]
            self.write("history.json", self.history)

    def work(self):
        while True:
            time.sleep(0.5)
            try:
                now = now_playing()
                playing = now["state"] == "playing" and now["sound"]
                self.remember(now)
                if now["state"] == "finished" and queue.state == "idle":
                    queue.stop_after = False
                with self.lock:
                    self.run_plans(playing)
                    stop = self.data["stop"] and time.time() >= self.data["stop"]
                    if stop:
                        self.data["stop"] = 0
                        self.save()
                if stop or not self.allowed():
                    if queue.state != "idle":
                        queue.stop()
                    if playing:
                        command("Pause")
            except Exception as error:  # zegar musi iść dalej
                print("zegar:", repr(error), file=sys.stderr, flush=True)


CLOCK_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def good_time(value):
    return isinstance(value, str) and bool(CLOCK_TIME.fullmatch(value))


def good_days(value):
    return isinstance(value, list) and all(type(d) is int and 0 <= d <= 6 for d in value)


def good_rules(value):
    return isinstance(value, list) and len(value) <= 20 and all(
        isinstance(r, dict) and good_days(r.get("days")) and r["days"] and good_time(r.get("from")) and good_time(r.get("to")) for r in value)


def full_state():
    now = now_playing()
    ends = time.time() + now["length"] - now["position"] if now["state"] == "playing" and now["length"] else None
    view = queue.view()
    left, unknown = queue.time_left(now)
    moving = now["state"] == "playing" if view["state"] == "playing" else not view["hold"]
    view.update(running=queue.running(), time_left=left, ends_at=time.time() + left if queue.running() and moving else None, unknown=unknown)
    return dict(now, track_ends_at=ends, queue=view, **clock_work.view())


def seek(to):
    now = read_now()
    uri = parse_link(now["url"])
    if uri and now["length"]:
        command("SetPosition", "objpath:/com/spotify/%s/%s" % tuple(uri.split(":")[1:]), "int64:%d" % (min(now["length"] - 1, max(0, to)) * 1e6))


def breaks():
    """Czy robić przerwy także poza kolejką (domyślnie tak)."""
    return not os.path.exists(os.path.join(FLAGS, "queue-only"))


def single_running():
    """Czy działa strażnik pojedynczego utworu: wtedy po utworze ma być koniec, a nie przerwa."""
    return bool(output_of("pgrep", "-f", r"panel\.py --(single|play-watch)"))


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


CROSSFADE = b"\x10\x0a\x1a\x02\x10"  # pozycja 10 w pliku ustawień Spotify; po niej 0 albo 1


def user_settings():
    try:
        with open("/home/spotify/.cache/spotify/user_settings", "rb") as f:
            return f.read()
    except OSError:
        return b""


def no_crossfade():
    return not os.path.exists(os.path.join(FLAGS, "crossfade"))


def apply_crossfade():
    """Przed startem Spotify wyłącza przenikanie utworów, chyba że w panelu na nie pozwolono."""
    data = user_settings()
    if no_crossfade() and CROSSFADE + b"\x01" in data:
        path = "/home/spotify/.cache/spotify/user_settings"
        with open(path + ".part", "wb") as f:
            f.write(data.replace(CROSSFADE + b"\x01", CROSSFADE + b"\x00"))
        os.replace(path + ".part", path)


def player_name():
    """Nazwa z Ustawień albo pusta: wtedy obowiązuje nazwa kontenera."""
    return clean_name(read_text(os.path.join(FLAGS, "name"))) or ""


def clean_name(name):
    """Nazwa urządzenia do 64 bajtów (tyle mieści nazwa komputera); None, gdy nieprawidłowa."""
    name = " ".join(name.split())
    return name if name.isprintable() and len(name.encode("utf-8", "replace")) <= 64 else None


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
            "status": status, "quality": quality(), "gap": gap(), "breaks": breaks(),
            "signal": signal_on(), "no_crossfade": no_crossfade(),
            "hours": {"on": clock_work.data["hours_on"], "rules": clock_work.data["hours"]},
            "name": player_name() or socket.gethostname(), **outputs()}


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
            self.json(200, full_state())
        elif path == "/api/history":
            if self.logged_in():
                self.json(200, {"items": clock_work.history})
            else:
                self.json(401, {})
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
            if not 0 <= size <= 1048576:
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
        if self.path == "/api/settings" and isinstance(data.get("signal"), bool):
            set_flag("signal", data["signal"])
            return self.json(200, settings())
        if self.path == "/api/settings" and isinstance(data.get("no_crossfade"), bool):
            set_flag("crossfade", not data["no_crossfade"])
            if data["no_crossfade"] and CROSSFADE + b"\x01" in user_settings():
                restart_spotify()
            return self.json(200, settings())
        if self.path == "/api/settings" and isinstance(data.get("hours"), dict):
            on, rules = data["hours"].get("on") is True, data["hours"].get("rules")
            if not on and not good_rules(rules):  # wyłączyć można zawsze, także z niedokończonym wierszem
                rules = clock_work.data["hours"]
            if not good_rules(rules):
                return self.json(400, {"error": "W każdym wierszu godzin zaznacz dni i podaj obie godziny."})
            if on and not rules:
                return self.json(400, {"error": "Dodaj godziny, w których muzyka może grać."})
            clock_work.set_zone(data.get("tz"))
            clock_work.set_hours(on, rules)
            return self.json(200, settings())
        if self.path == "/api/history" and data.get("action") == "clear":
            clock_work.history = []
            clock_work.write("history.json", [])
            return self.json(200, {})
        if self.path == "/api/stop":
            clock_work.set_zone(data.get("tz"))
            if data.get("after") is True:
                if read_now()["state"] != "playing":
                    return self.json(400, {"error": "Teraz nic nie gra."})
                queue.stop_after = True
            elif data.get("cancel") is True:
                queue.stop_after = False
                clock_work.set_stop("")
            elif good_time(data.get("time")):
                clock_work.set_stop(data["time"])
            else:
                return self.json(400, {"error": "Podaj godzinę."})
            return self.json(200, {})
        if self.path == "/api/plan":
            if data.get("action") == "add":
                if not good_time(data.get("time")) or not good_days(data.get("days")):
                    return self.json(400, {"error": "Podaj godzinę startu."})
                clock_work.set_zone(data.get("tz"))
                if not clock_work.add_plan(data["time"], sorted(set(data["days"]))):
                    return self.json(400, {"error": "Kolejka jest pusta. Najpierw dodaj do niej utwory."})
            elif data.get("action") in ("remove", "back"):
                clock_work.drop_plan(str(data.get("id", "")), data["action"] == "back")
            else:
                return self.json(400, {"error": "Nieznane polecenie"})
            return self.json(200, {})
        if self.path == "/api/seek" and type(data.get("to")) in (int, float) and math.isfinite(data["to"]):
            seek(data["to"])
            return self.json(200, {})
        if (self.path in ("/api/play", "/api/resume") or self.path == "/api/queue" and data.get("action") == "start") and not clock_work.allowed():
            return self.json(400, {"error": clock_work.closed_text()})
        if self.path == "/api/settings" and isinstance(data.get("breaks"), bool):
            set_flag("queue-only", not data["breaks"])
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
        if self.path == "/api/settings" and isinstance(data.get("name"), str):
            name = clean_name(data["name"])
            if name is None:
                return self.json(400, {"error": "Nazwa jest za długa albo zawiera niedozwolone znaki."})
            if (name or socket.gethostname()) != (player_name() or socket.gethostname()):
                with open(os.path.join(FLAGS, "name"), "w", encoding="utf-8") as f:
                    f.write(name)
                restart_spotify()
            return self.json(200, settings())
        if self.path == "/api/play" and isinstance(data.get("link"), str):
            uri = parse_link(data["link"])
            if not data["link"].strip():  # bez linku: to, co jest, od początku
                now = read_state()
                if not parse_link(now["url"]):
                    return self.json(400, {"error": "Nie ma czego odtworzyć od początku. Wklej link ze Spotify."})
                if queue.repeat():
                    pass
                elif now["state"] == "finished":
                    play_in_background(parse_link(now["url"]))
                else:
                    threading.Thread(target=restart, daemon=True).start()
                return self.json(200, {})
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
                kinds = [u.split(":")[1] if u else "" for u in uris]
                if not uris or not set(kinds) <= {"track", "episode", "playlist", "album"}:
                    return self.json(400, {"error": "Do kolejki dodasz linki do utworów, playlist i albumów."})
                if kinds.count("playlist") + kinds.count("album") > 10:
                    return self.json(400, {"error": "Naraz dodasz najwyżej 10 playlist lub albumów."})
                tracks, skipped, cut = [], 0, False
                for uri, kind in zip(uris, kinds):
                    if kind in ("track", "episode"):
                        tracks.append((uri, "", 0))
                        continue
                    result = whole_list(uri)
                    if not result or not result[0]:
                        return self.json(400, {"error": "Nie udało się wczytać utworów z linku. Zaznacz w Spotify wszystkie utwory "
                                                        "tej playlisty, skopiuj je i wklej tutaj."})
                    tracks += result[0]
                    skipped, cut = skipped + result[1], cut or result[2]
                queue.add(tracks)
                notes = []
                if cut:
                    notes.append(f"Udało się wczytać tylko pierwsze {LIST_LIMIT} utworów z playlisty. "
                                 "Pozostałe zaznacz w Spotify, skopiuj i wklej tutaj.")
                if skipped:
                    notes.append(f"Pominięte, bo niedostępne: {skipped}.")
                return self.json(200, {"note": " ".join(notes)})
            elif action == "start":
                queue.start()
            elif action == "hold":
                queue.set_hold(data.get("on") is True)
            elif action == "remove":
                queue.remove(str(data.get("id", "")))
            elif action == "clear":
                queue.remove("")
            elif action == "move" and type(data.get("to")) is int:
                queue.move(str(data.get("id", "")), data["to"])
            elif action == "shuffle":
                queue.shuffle()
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
    elif sys.argv[1:] == ["--status-json"]:
        state = panel_state() or dict(read_state(), time=time.time(), queue=None)
        print(json.dumps(state, ensure_ascii=False, indent=2))
        sys.exit(1 if state["state"] == "offline" else 0)
    elif sys.argv[1:] == ["--allowed"]:
        clock_work = Clock()
        if not clock_work.allowed():
            sys.exit("Błąd: " + clock_work.closed_text())
    elif sys.argv[1:] == ["--status-full"]:
        clock_work = Clock()
        print_status(full=True)
    elif sys.argv[1:] == ["--restart"]:  # po zakończonym utworze wypisuje jego URI: trzeba go puścić od nowa ze strażnikiem
        state = read_state()
        if state["state"] == "finished" and parse_link(state["url"]):
            print(parse_link(state["url"]))
        elif not restart():
            sys.exit("Błąd: nie ma czego odtworzyć od początku, podaj link")
    elif sys.argv[1:] == ["--single"]:
        single()
    elif sys.argv[1:2] == ["--play"] and len(sys.argv) == 3:
        play(sys.argv[2])
    elif sys.argv[1:] == ["--apply-name"]:  # jako root w przestrzeni nazw aplikacji Spotify
        if player_name():
            socket.sethostname(player_name())
    elif sys.argv[1:2] == ["--as-player"] and len(sys.argv) == 3:
        if player_name():
            socket.sethostname(player_name())
        os.execv("/usr/bin/setpriv", ["setpriv", "--ambient-caps=-all", "--inh-caps=-all", "/usr/bin/spotify", "--uri=" + sys.argv[2]])
    elif sys.argv[1:] == ["--apply-quality"]:  # przed startem Spotify, bo działająca aplikacja nadpisuje swój plik
        apply_quality()
        apply_crossfade()
    elif sys.argv[1:] == ["--apply-output"]:  # po starcie dźwięku, bo alsactl przywraca domyślne przełączniki
        if read_text(os.path.join(FLAGS, "output")) in OUTPUTS:
            apply_output(read_text(os.path.join(FLAGS, "output")))
    else:
        queue, clock_work = Queue(), Clock()
        threading.Thread(target=clock_work.work, daemon=True).start()
        threading.Thread(target=queue.follow, daemon=True).start()
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
