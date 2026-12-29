#!/usr/bin/env bash
# Działa wewnątrz kontenera Debian 13: install.sh install|update
# Uruchamia go ct/spotify-player.sh albo polecenie update, z katalogu /opt/spotify-player.
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive

MODE="${1:-install}"
FILES="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/files"
STATE=/var/lib/spotify-player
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
quiet apt-get install -y curl ca-certificates gpg git openssh-client python3 alsa-utils xvfb openbox dbus-x11 x11-utils tzdata pulseaudio-utils
quiet apt-get install -y --no-install-recommends pulseaudio x11vnc novnc websockify xdotool xclip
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
repo="$(sed -n '/^REPO=/p' "$CONF" 2>/dev/null || true)"
{ echo "SOUND=$CARD,$DEV"; [[ -z "$repo" ]] || echo "$repo"; } > "$CONF.part"
mv -f "$CONF.part" "$CONF"
# Spotify potrzebuje PulseAudio. Jedyne wyjście to karta serwera.
quiet systemctl --global mask pulseaudio.service pulseaudio.socket
cat > /etc/spotify-sound.pa <<A
load-module module-alsa-sink device=hw:${CARD},${DEV} sink_name=glosniki format=s32le rate=44100
load-module module-native-protocol-unix socket=/run/spotify-sound/native auth-anonymous=0
load-module module-suspend-on-idle timeout=5
set-default-sink glosniki
A
cat > /etc/asound.conf <<A
pcm.!default { type plug slave.pcm "hw:${CARD},${DEV}" }
ctl.!default { type hw card ${CARD} }
A
if [[ "$MODE" == install ]]; then
  # Pełny poziom, głośność reguluje się w Spotify albo na wzmacniaczu lub mikserze. HDMI nie ma tych regulatorów.
  for c in Master Front Headphone; do quiet amixer -c"$CARD" sset "$c" 100% unmute || true; done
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

cat > /etc/systemd/system/spotify-sound.service <<A
[Unit]
Description=Dźwięk Spotify na kartę serwera (PulseAudio)
[Service]
User=spotify
RuntimeDirectory=spotify-sound
RuntimeDirectoryMode=0700
Environment=HOME=/home/spotify PULSE_RUNTIME_PATH=/run/spotify-sound
ExecStartPre=-+/usr/sbin/alsactl restore ${CARD}
ExecStart=/usr/bin/pulseaudio -n -F /etc/spotify-sound.pa --daemonize=no --use-pid-file=no --exit-idle-time=-1 --disallow-exit --realtime=no --high-priority=no --log-target=stderr
ExecStartPost=-/usr/bin/python3 -I /opt/spotify-player/files/panel.py --apply-output
Restart=on-failure
RestartSec=5
[Install]
WantedBy=multi-user.target
A

cat > /etc/systemd/system/spotify-player.service <<'A'
[Unit]
Description=Oficjalna aplikacja Spotify (głośnik Connect)
Requires=spotify-screen.service spotify-sound.service
After=spotify-screen.service spotify-sound.service network-online.target
Wants=network-online.target
[Service]
User=spotify
Environment=DISPLAY=:7 HOME=/home/spotify PULSE_SERVER=unix:/run/spotify-sound/native
ExecStartPre=/bin/sleep 2
ExecStartPre=-/usr/bin/python3 -I /opt/spotify-player/files/panel.py --apply-quality
ExecStart=+/usr/bin/unshare --uts /bin/sh /opt/spotify-player/files/start-spotify
Restart=always
RestartSec=3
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

install -m755 "$FILES/player" "$FILES/spotify-podglad" "$FILES/update" /usr/bin/
rm -f /usr/bin/spotify-graj  # poprzednia nazwa polecenia player

install -d -m755 "$STATE"
install -d -m755 -o spotify -g spotify /var/lib/spotify-panel
if [[ ! -f "$STATE/deploy-key" ]]; then
  quiet ssh-keygen -q -t ed25519 -N "" -C spotify-player -f "$STATE/deploy-key"
fi
install -m644 "$FILES/spotify-panel.service" /etc/systemd/system/spotify-panel.service

cat > /etc/systemd/system/spotify-update.service <<'A'
[Unit]
Description=Aktualizacja Spotify Player z repozytorium
After=network-online.target
Wants=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/update --auto
TimeoutStartSec=30min
A

cat > /etc/systemd/system/spotify-update.path <<'A'
[Unit]
Description=Aktualizuj teraz (z panelu)
[Path]
PathExists=/var/lib/spotify-panel/update-now
[Install]
WantedBy=multi-user.target
A

cat > /etc/systemd/system/spotify-update.timer <<'A'
[Unit]
Description=Nocna aktualizacja, jeśli jest włączona w panelu
[Timer]
OnCalendar=*-*-* 04:00
RandomizedDelaySec=30min
[Install]
WantedBy=timers.target
A

cat > /etc/profile.d/spotify-player.sh <<'A'
if [ -t 1 ]; then
  printf '\n  Spotify Player\n'
  printf '    player play "link"    puszcza utwór, album lub playlistę (samo player: pomoc)\n'
  printf '    spotify-podglad       okno Spotify w przeglądarce, np. do logowania\n'
  printf '    player password       login i hasło do panelu\n    update                aktualizacja\n\n  Panel: http://%s:8080\n\n' "$(hostname -I | awk '{print $1}')"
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
quiet systemctl enable spotify-screen spotify-sound spotify-player spotify-panel spotify-update.path spotify-update.timer
msg_ok "Usługi i polecenia"

msg_info "Uruchamianie Spotify"
systemctl stop spotify-player 2>/dev/null || true
systemctl restart spotify-screen spotify-sound spotify-update.path spotify-update.timer
systemctl start spotify-player
# Panel startuje od nowa tylko po zmianie, bo restart wylogowuje z ustawień.
sum="$(cat "$FILES/panel.py" "$FILES/spotify-panel.service" | sha256sum)"
if [[ "$sum" != "$(cat "$STATE/panel.sum" 2>/dev/null || true)" ]] || ! systemctl is-active --quiet spotify-panel; then
  systemctl restart spotify-panel
  echo "$sum" > "$STATE/panel.sum"
fi
sleep 6
for s in spotify-sound spotify-player spotify-panel; do
  systemctl is-active --quiet "$s" || { msg_error "Usługa $s nie działa: journalctl -u $s"; exit 1; }
done
quiet apt-get -y autoremove
quiet apt-get clean
rm -f /etc/dpkg/dpkg.cfg.d/spotify-player-install
sync
msg_ok "Spotify działa"
