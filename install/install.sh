#!/usr/bin/env bash
# Działa wewnątrz kontenera Debian 13. Można uruchomić ponownie.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C

CARD="${CARD:-0}"
VOLUME="${VOLUME:-60%}"
KEY_ID=5384CE82BA52C83A
KEY_FPR=E1096BCBFF6D418796DE78515384CE82BA52C83A

echo "Instaluję pakiety"
apt-get update -qq
apt-get install -y -qq curl ca-certificates gpg alsa-utils apulse xvfb openbox dbus-x11 x11-utils >/dev/null
apt-get install -y -qq --no-install-recommends x11vnc novnc websockify >/dev/null

echo "Dodaję oficjalne repozytorium Spotify"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fsS -m 30 "https://download.spotify.com/debian/pubkey_${KEY_ID}.asc" -o "$TMP/key.asc"
gpg --batch --show-keys --with-colons "$TMP/key.asc" 2>/dev/null | grep -q "^fpr:.*:${KEY_FPR}:" \
  || { echo "Błąd: klucz repozytorium Spotify ma inny odcisk niż oczekiwany" >&2; exit 1; }
install -d -m755 /etc/apt/keyrings
gpg --batch --yes --dearmor -o /etc/apt/keyrings/spotify.gpg "$TMP/key.asc"
chmod 644 /etc/apt/keyrings/spotify.gpg
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/spotify.gpg] https://repository.spotify.com stable non-free" \
  > /etc/apt/sources.list.d/spotify.list
apt-get update -qq
apt-get install -y -qq spotify-client >/dev/null

id spotify >/dev/null 2>&1 || useradd -m -s /usr/sbin/nologin -G audio spotify

echo "Ustawiam wyjście na kartę $CARD"
cat > /etc/asound.conf <<A
pcm.!default { type plug slave.pcm "hw:${CARD},0" }
ctl.!default { type hw card ${CARD} }
A
amixer -q -c"$CARD" sset Master "$VOLUME" unmute || echo "Uwaga: karta nie ma regulatora Master"
alsactl store "$CARD" || true

cat > /etc/systemd/system/spotify-screen.service <<'A'
[Unit]
Description=Niewidoczny ekran dla Spotify
[Service]
User=spotify
ExecStart=/usr/bin/Xvfb :7 -screen 0 1024x700x24 -nolisten tcp
Restart=on-failure
[Install]
WantedBy=multi-user.target
A

cat > /etc/systemd/system/spotify-player.service <<'A'
[Unit]
Description=Oficjalna aplikacja Spotify (głośnik Connect)
Requires=spotify-screen.service
After=spotify-screen.service network-online.target
Wants=network-online.target
[Service]
User=spotify
Environment=DISPLAY=:7 HOME=/home/spotify
ExecStartPre=/bin/sleep 2
ExecStart=/usr/bin/dbus-run-session -- /usr/bin/apulse /usr/bin/spotify
Restart=on-failure
RestartSec=10
[Install]
WantedBy=multi-user.target
A

cat > /etc/systemd/system/spotify-podglad-vnc.service <<'A'
[Unit]
Description=Tymczasowy podgląd okna Spotify (tylko lokalnie)
Requires=spotify-screen.service
After=spotify-screen.service
PartOf=spotify-podglad.service
[Service]
User=spotify
ExecStart=/usr/bin/x11vnc -display :7 -localhost -rfbport 5907 -rfbauth /home/spotify/.podglad/haslo -forever -shared -noxdamage
A

cat > /etc/systemd/system/spotify-podglad.service <<'A'
[Unit]
Description=Tymczasowy podgląd okna Spotify w przeglądarce (30 min)
Requires=spotify-podglad-vnc.service
After=spotify-podglad-vnc.service
[Service]
User=spotify
ExecStart=/usr/bin/websockify --web /usr/share/novnc 6080 127.0.0.1:5907
RuntimeMaxSec=1800
A

cat > /usr/bin/spotify-podglad <<'A'
#!/usr/bin/env bash
# Włącza na 30 minut podgląd okna Spotify z nowym hasłem. "spotify-podglad stop" wyłącza go od razu.
set -euo pipefail
if [ "${1:-}" = stop ]; then
  systemctl stop spotify-podglad spotify-podglad-vnc
  echo "Podgląd wyłączony."
  exit 0
fi
PASS="$(head -c 512 /dev/urandom | LC_ALL=C tr -dc 'a-hjkmnp-z2-9')"
PASS="${PASS:0:8}"
systemctl stop spotify-podglad spotify-podglad-vnc 2>/dev/null || true
install -d -o spotify -g spotify -m700 /home/spotify/.podglad
x11vnc -storepasswd "$PASS" /home/spotify/.podglad/haslo >/dev/null 2>&1
chown spotify:spotify /home/spotify/.podglad/haslo
chmod 600 /home/spotify/.podglad/haslo
systemctl start spotify-podglad
echo "Adres: http://$(hostname -I | awk '{print $1}'):6080/vnc.html"
echo "Hasło: $PASS"
echo "Podgląd wyłączy się sam po 30 minutach."
A
chmod 755 /usr/bin/spotify-podglad

cat > /usr/bin/spotify-graj <<'GRAJ_KONIEC'
#!/usr/bin/env bash
# Steruje oficjalną aplikacją Spotify z konsoli (interfejs MPRIS).
set -euo pipefail

pomoc() {
  cat <<'P'
Użycie:
  spotify-graj <link lub URI>   uruchamia utwór, album, playlistę lub wykonawcę
  spotify-graj pauza            wstrzymuje
  spotify-graj wznow            wznawia
  spotify-graj nastepny         następny utwór
  spotify-graj poprzedni        poprzedni utwór
  spotify-graj co               pokazuje, co teraz gra
Przykład:
  spotify-graj "https://open.spotify.com/track/ID"
P
}

die() { echo "Błąd: $*" >&2; exit 1; }

wyslij() {
  runuser -u spotify -- env DBUS_SESSION_BUS_ADDRESS="$BUS" dbus-send --session --print-reply --reply-timeout=8000 \
    --dest=org.mpris.MediaPlayer2.spotify /org/mpris/MediaPlayer2 "$@"
}

odtwarzacz() { wyslij "org.mpris.MediaPlayer2.Player.$1" "${@:2}" >/dev/null || die "Spotify nie przyjęło polecenia"; }

wlasciwosc() {
  wyslij org.freedesktop.DBus.Properties.Get string:org.mpris.MediaPlayer2.Player string:"$1"
}

co_gra() {
  local dane stan
  stan="$(wlasciwosc PlaybackStatus | sed -n 's/.*string "\(.*\)".*/\1/p')"
  dane="$(wlasciwosc Metadata)"
  case "$stan" in Playing) stan="Gra" ;; Paused) stan="Pauza" ;; *) stan="Zatrzymane" ;; esac
  echo "$stan: $(awk '
    /string "xesam:artist"/ {a=1; next}
    /string "xesam:title"/  {t=1; next}
    (a || t) && /string "/ { v=$0; sub(/^[^"]*"/, "", v); sub(/"$/, "", v); if (a) {artist=v; a=0} else {title=v; t=0} }
    END { if (title == "") print "(brak utworu)"; else print artist " - " title }' <<<"$dane")"
}

[ $# -ge 1 ] || { pomoc; exit 1; }
case "$1" in -h|--help|pomoc) pomoc; exit 0 ;; esac
[ "$(id -u)" = 0 ] || die "uruchom jako root"

BUS=""
for p in $(pgrep -u spotify -x spotify || true); do
  BUS="$(tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | sed -n 's/^DBUS_SESSION_BUS_ADDRESS=//p' | head -1)"
  [ -n "$BUS" ] && break
done
[ -n "$BUS" ] || die "Spotify nie działa (systemctl status spotify-player)"

case "$1" in
  pauza) odtwarzacz Pause ;;
  wznow) odtwarzacz Play ;;
  nastepny) odtwarzacz Next ;;
  poprzedni) odtwarzacz Previous ;;
  co) co_gra; exit 0 ;;
  *)
    if [[ "$1" =~ ^https://open\.spotify\.com/(intl-[a-z-]+/)?(track|album|playlist|artist|episode|show)/([A-Za-z0-9]{22})([/?#].*)?$ ]]; then
      URI="spotify:${BASH_REMATCH[2]}:${BASH_REMATCH[3]}"
    elif [[ "$1" =~ ^spotify:(track|album|playlist|artist|episode|show):[A-Za-z0-9]{22}$ ]]; then
      URI="$1"
    else
      die "podaj link z open.spotify.com albo URI spotify:track:..."
    fi
    odtwarzacz OpenUri "string:$URI"
    ;;
esac
sleep 3
STAN="$(co_gra)"
echo "$STAN"
if [[ "$STAN" == Gra:* ]] && ! grep -qs '^state: RUNNING' /proc/asound/card*/pcm0p/sub0/status; then
  echo "Uwaga: karta serwera nic nie odbiera, więc muzyka gra pewnie na innym urządzeniu (np. telefonie)." >&2
  echo "W aplikacji Spotify na telefonie wybierz na liście urządzeń ten kontener." >&2
fi
GRAJ_KONIEC
chmod 755 /usr/bin/spotify-graj

systemctl daemon-reload
systemctl enable spotify-screen spotify-player >/dev/null 2>&1
systemctl restart spotify-screen spotify-player
echo "Spotify uruchomione na niewidocznym ekranie."
