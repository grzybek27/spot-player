#!/usr/bin/env bash
# Działa wewnątrz kontenera Debian 13: install.sh install|update
# Kopiuje go i uruchamia ct/spotify-player.sh.
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive

MODE="${1:-install}"
CONF=/etc/spotify-player.conf
LOG=/var/log/spotify-player-install.log
KEY_ID=5384CE82BA52C83A
KEY_FPR=E1096BCBFF6D418796DE78515384CE82BA52C83A

YW=$'\033[33m'; GN=$'\033[1;92m'; RD=$'\033[01;31m'; CL=$'\033[m'
msg_info()  { printf ' %s⏳%s %s...\n' "$YW" "$CL" "$1"; }
msg_ok()    { printf ' %s✔️ %s %s\n' "$GN" "$CL" "$1"; }
msg_error() { printf ' %s✖️ %s %s\n' "$RD" "$CL" "$1" >&2; }
trap 'msg_error "Błąd w linii $LINENO: $BASH_COMMAND"; tail -n 15 "$LOG" >&2 || true' ERR
: > "$LOG"
quiet() { "$@" >>"$LOG" 2>&1; }

# Nowy kontener: bez czekania na zapis każdego pliku (na ZFS wielokrotnie szybciej). Przy aktualizacji zapis jest bezpieczny.
if [[ "$MODE" == install ]]; then
  echo force-unsafe-io > /etc/dpkg/dpkg.cfg.d/spotify-player-install
else
  rm -f /etc/dpkg/dpkg.cfg.d/spotify-player-install
fi

[[ $EUID -eq 0 ]] || { msg_error "Uruchom jako root"; exit 1; }
[[ "$MODE" == install || "$MODE" == update ]] || { msg_error "Użycie: install.sh install|update"; exit 1; }

# Przy aktualizacji wyjście dźwięku pochodzi z zapisanych ustawień.
if [[ -z "${CARD:-}" || -z "${DEV:-}" ]]; then
  saved="$(sed -n 's/^SOUND=\([0-9]*,[0-9]*\)$/\1/p' "$CONF" 2>/dev/null || true)"
  [[ -n "$saved" ]] || saved="$(sed -n 's/.*"hw:\([0-9]*,[0-9]*\)".*/\1/p' /etc/asound.conf 2>/dev/null | head -1 || true)"
  saved="${saved:-0,0}"; CARD="${saved%,*}"; DEV="${saved#*,}"
fi

msg_info "Instalowanie pakietów"
quiet dpkg --force-confold --configure -a  # dokańcza ewentualną przerwaną aktualizację
quiet apt-get update
if [[ "$MODE" == update ]]; then
  quiet apt-get -y -o Dpkg::Options::=--force-confold --fix-broken install
  quiet apt-get -y -o Dpkg::Options::=--force-confold upgrade
fi
quiet apt-get install -y curl ca-certificates gpg alsa-utils apulse xvfb openbox dbus-x11 x11-utils
quiet apt-get install -y --no-install-recommends x11vnc novnc websockify
msg_ok "Pakiety"

msg_info "Instalowanie Spotify z oficjalnego repozytorium"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
quiet curl -fsS -m 30 "https://download.spotify.com/debian/pubkey_${KEY_ID}.asc" -o "$TMP/key.asc"
if ! gpg --batch --show-keys --with-colons "$TMP/key.asc" 2>>"$LOG" | grep "^fpr:.*:${KEY_FPR}:" >/dev/null; then
  msg_error "Klucz repozytorium Spotify ma inny odcisk niż oczekiwany"; exit 1
fi
install -d -m755 /etc/apt/keyrings
quiet gpg --batch --yes --dearmor -o /etc/apt/keyrings/spotify.gpg "$TMP/key.asc"
chmod 644 /etc/apt/keyrings/spotify.gpg
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/spotify.gpg] https://repository.spotify.com stable non-free" \
  > /etc/apt/sources.list.d/spotify.list
quiet apt-get update
quiet apt-get install -y spotify-client
id spotify &>/dev/null || useradd -m -s /usr/sbin/nologin -G audio spotify
msg_ok "Spotify $(dpkg-query -W -f='${Version}' spotify-client | sed 's/^1://; s/\.g[0-9a-f]*$//')"

msg_info "Ustawianie dźwięku"
echo "SOUND=$CARD,$DEV" > "$CONF"
cat > /etc/asound.conf <<A
pcm.!default { type plug slave.pcm "hw:${CARD},${DEV}" }
ctl.!default { type hw card ${CARD} }
A
if [[ "$MODE" == install ]]; then
  quiet amixer -c"$CARD" sset Master 60% unmute || true  # wyjścia HDMI nie mają regulatora Master
fi
quiet alsactl store "$CARD" || true
msg_ok "Wyjście dźwięku $CARD,$DEV"

msg_info "Tworzenie usług i poleceń"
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

cat > /etc/systemd/system/spotify-player.service <<A
[Unit]
Description=Oficjalna aplikacja Spotify (głośnik Connect)
Requires=spotify-screen.service
After=spotify-screen.service network-online.target
Wants=network-online.target
[Service]
User=spotify
Environment=DISPLAY=:7 HOME=/home/spotify
ExecStartPre=-+/usr/sbin/alsactl restore ${CARD}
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

cat > /usr/bin/spotify-podglad <<'PODGLAD_KONIEC'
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
PODGLAD_KONIEC

cat > /usr/bin/player <<'PLAYER_KONIEC'
#!/usr/bin/env bash
# Steruje oficjalną aplikacją Spotify z konsoli (interfejs MPRIS).
set -euo pipefail

pomoc() {
  cat <<'P'
Użycie:
  player play <link lub URI>   puszcza utwór, album, playlistę lub wykonawcę
  player play                  wznawia odtwarzanie
  player pause                 wstrzymuje
  player next                  następny utwór
  player prev                  poprzedni utwór
  player status                pokazuje, co teraz gra
Przykład:
  player play "https://open.spotify.com/track/ID"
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
  play)
    if [ $# -lt 2 ]; then
      odtwarzacz Play
    else
      if [[ "$2" =~ ^https://open\.spotify\.com/(intl-[a-z-]+/)?(track|album|playlist|artist|episode|show)/([A-Za-z0-9]{22})([/?#].*)?$ ]]; then
        URI="spotify:${BASH_REMATCH[2]}:${BASH_REMATCH[3]}"
      elif [[ "$2" =~ ^spotify:(track|album|playlist|artist|episode|show):[A-Za-z0-9]{22}$ ]]; then
        URI="$2"
      else
        die "podaj link z open.spotify.com albo URI spotify:track:..."
      fi
      odtwarzacz OpenUri "string:$URI"
    fi
    ;;
  pause) odtwarzacz Pause ;;
  next) odtwarzacz Next ;;
  prev) odtwarzacz Previous ;;
  status) co_gra; exit 0 ;;
  *) pomoc >&2; exit 1 ;;
esac
sleep 3
STAN="$(co_gra)"
echo "$STAN"
if [[ "$STAN" == Gra:* ]] && ! grep -qs '^state: RUNNING' /proc/asound/card*/pcm*p/sub0/status; then
  echo "Uwaga: karta serwera nic nie odbiera, więc muzyka gra pewnie na innym urządzeniu (np. telefonie)." >&2
  echo "W aplikacji Spotify na telefonie wybierz na liście urządzeń ten kontener." >&2
fi
PLAYER_KONIEC

cat > /usr/bin/update <<'A'
#!/usr/bin/env bash
# Aktualizuje Spotify i system w tym kontenerze.
set -euo pipefail
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
[ "$(id -u)" = 0 ] || { echo "Uruchom jako root" >&2; exit 1; }
wersja() { dpkg-query -W -f='${Version}' spotify-client; }
przed="$(wersja)"
echo "Aktualizuję pakiety..."
dpkg --force-confold --configure -a >/dev/null
apt-get update -qq
apt-get -y -qq -o Dpkg::Options::=--force-confold --fix-broken install >/dev/null
apt-get -y -qq -o Dpkg::Options::=--force-confold upgrade >/dev/null
po="$(wersja)"
if [ "$przed" = "$po" ]; then
  echo "Spotify jest aktualne ($po)."
else
  systemctl restart spotify-player
  echo "Zaktualizowano Spotify: $przed -> $po"
fi
A
chmod 755 /usr/bin/spotify-podglad /usr/bin/player /usr/bin/update
rm -f /usr/bin/spotify-graj  # poprzednia nazwa polecenia player

cat > /etc/profile.d/spotify-player.sh <<'A'
if [ -t 1 ]; then
  printf '\n  Spotify Player\n'
  printf '    player play "link"    puszcza utwór, album lub playlistę (samo player: pomoc)\n'
  printf '    spotify-podglad       okno Spotify w przeglądarce, np. do logowania\n'
  printf '    update                aktualizacja\n\n'
fi
A

# Konsola w panelu Proxmoxa bez pytania o hasło (jak w community-scripts); kontener nie ma hasła roota.
install -d /etc/systemd/system/container-getty@1.service.d
cat > /etc/systemd/system/container-getty@1.service.d/override.conf <<'A'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --noclear --keep-baud tty%I 115200,38400,9600 $TERM
A
systemctl daemon-reload
systemctl restart container-getty@1.service
quiet systemctl enable spotify-screen spotify-player
msg_ok "Usługi i polecenia"

msg_info "Uruchamianie Spotify"
systemctl restart spotify-screen spotify-player
sleep 6
systemctl is-active --quiet spotify-player || { msg_error "Spotify się nie uruchomiło: journalctl -u spotify-player"; exit 1; }
quiet apt-get -y autoremove
quiet apt-get clean
rm -f /etc/dpkg/dpkg.cfg.d/spotify-player-install
sync
msg_ok "Spotify działa"
