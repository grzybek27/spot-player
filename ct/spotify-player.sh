#!/usr/bin/env bash
# Spotify Player: oficjalna aplikacja Spotify jako głośnik Connect (LXC dla Proxmox VE)
# Styl skryptów community-scripts.org. Uruchom na HOŚCIE Proxmox jako root:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/grzybek27/spot-player/main/ct/spotify-player.sh)"
#   ... -- update [CTID]                      z tym dopiskiem: aktualizacja istniejącego kontenera
#   bash ct/spotify-player.sh [update CTID]   z pobranego folderu
#
# Bez okienek: NONINTERACTIVE=1 i dowolne z:
#   var_ctid var_hostname var_cpu var_ram var_disk var_storage var_bridge
#   var_login=admin var_password=... (bez hasła konto ustawia się potem: player password)
#   var_net=dhcp|192.168.1.50/24 var_gateway var_onboot=1|0 var_sound=karta,urządzenie
set -Eeuo pipefail
umask 022

APP="Spotify Player"
TAG="spotify-player"
BT="$APP: instalator LXC"
NI="${NONINTERACTIVE:-0}"
REPO="${SPOTIFY_PLAYER_REPO:-grzybek27/spot-player}"
# Przez bash -c "$(curl ...)" nie ma folderu skryptu: pliki pobiera fetch_source.
ROOT_DIR=""
if [[ -f "${BASH_SOURCE[0]:-}" ]]; then ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; fi
COMMIT=""
WORK=""
CREATED=""

YW=$'\033[33m'; GN=$'\033[1;92m'; RD=$'\033[01;31m'; BL=$'\033[36m'; BD=$'\033[1m'; CL=$'\033[m'
msg_info()  { printf ' %s⏳%s %s...\n' "$YW" "$CL" "$1"; }
msg_ok()    { printf ' %s✔️ %s %s\n' "$GN" "$CL" "$1"; }
msg_error() { printf ' %s✖️ %s %s\n' "$RD" "$CL" "$1" >&2; }
die()       { msg_error "$1"; exit 1; }
on_exit() {
  local code=$?
  if [[ -n "$WORK" ]]; then rm -rf "$WORK"; fi
  if [[ $code -ne 0 && -n "$CREATED" ]]; then
    msg_error "Instalacja przerwana, kontener $CREATED został. Usunięcie: pct stop $CREATED; pct destroy $CREATED"
  fi
}
trap 'msg_error "Błąd w linii $LINENO: $BASH_COMMAND"' ERR
trap on_exit EXIT

header_info() {
  if [[ "$NI" != 1 && -t 1 && -n "${TERM:-}" ]]; then clear || true; fi
  cat <<'H'
   _____             __  _ ____         ____  __
  / ___/____  ____  / /_(_) __/_  __   / __ \/ /___ ___  _____  _____
  \__ \/ __ \/ __ \/ __/ / /_/ / / /  / /_/ / / __ `/ / / / _ \/ ___/
 ___/ / /_/ / /_/ / /_/ / __/ /_/ /  / ____/ / /_/ / /_/ /  __/ /
/____/ .___/\____/\__/_/_/  \__, /  /_/   /_/\__,_/\__, /\___/_/
    /_/                    /____/                 /____/
H
  printf '%s  Oficjalna aplikacja Spotify • głośnik Connect%s\n\n' "$BL" "$CL"
}

wt() { whiptail --backtitle "$BT" "$@" 3>&1 1>&2 2>&3; }
ask_input() { wt --title "$1" --inputbox "$2" 10 70 "$3" || die "Anulowano"; }

pick_storage() {
  if [[ -n "${var_storage:-}" ]]; then STORAGE="$var_storage"; return; fi
  local list items=() name free
  list=$(pvesm status -content rootdir 2>/dev/null | awk 'NR>1 && $3=="active" {print $1, $6}' | sort -k2 -nr)
  [[ -n "$list" ]] || die "Brak magazynu na dyski kontenerów"
  if [[ "$NI" == 1 || $(wc -l <<<"$list") -eq 1 ]]; then STORAGE=$(head -1 <<<"$list" | cut -d' ' -f1); return; fi
  while read -r name free; do items+=("$name" "wolne: $((free / 1024 / 1024)) GiB"); done <<<"$list"
  STORAGE=$(wt --title "Magazyn" --menu "Gdzie utworzyć dysk kontenera?" 16 60 6 "${items[@]}") || die "Anulowano"
}

pick_sound() {  # wynik: CARD i DEV
  local items=() line id desc
  while IFS= read -r line; do  # np. "00-00: ALC897 Analog : ALC897 Analog : playback 1 : capture 1"
    [[ "$line" == *playback* && "$line" =~ ^([0-9]+)-([0-9]+):\ ([^:]*) ]] || continue
    id="$((10#${BASH_REMATCH[1]})),$((10#${BASH_REMATCH[2]}))"; desc="${BASH_REMATCH[3]% }"
    [[ -e "/dev/snd/pcmC${id%,*}D${id#*,}p" ]] && items+=("$id" "$desc")
  done < <(cat /proc/asound/pcm 2>/dev/null)
  [[ ${#items[@]} -gt 0 ]] || die "Host nie ma wyjścia dźwięku (sprawdź: cat /proc/asound/pcm)"
  local sel="${var_sound:-${items[0]}}"
  if [[ -z "${var_sound:-}" && "$NI" != 1 && ${#items[@]} -gt 2 ]]; then
    sel=$(wt --title "Wyjście dźwięku" --menu "Gdzie są podłączone głośniki?\nAnalog = zwykłe gniazdo audio, HDMI = monitor lub telewizor." 18 70 8 "${items[@]}") || die "Anulowano"
  fi
  [[ "$sel" =~ ^[0-9]+,[0-9]+$ ]] || die "Wyjście dźwięku podaj jako karta,urządzenie (np. 0,0)"
  CARD="${sel%,*}"; DEV="${sel#*,}"
  [[ -e "/dev/snd/pcmC${CARD}D${DEV}p" ]] || die "Nie ma wyjścia dźwięku $sel"
}

ensure_template() {
  local store name
  store=$(pvesm status -content vztmpl 2>/dev/null | awk 'NR>1 && $3=="active" {print $1; exit}')
  [[ -n "$store" ]] || die "Brak magazynu na szablony"
  TEMPLATE=$(pveam list "$store" 2>/dev/null | awk '{print $1}' | grep -E 'debian-13-standard_.*_amd64' | sort -V | tail -1 || true)
  if [[ -z "$TEMPLATE" ]]; then
    msg_info "Pobieranie szablonu Debian 13"
    pveam update >/dev/null
    name=$(pveam available --section system | awk '{print $2}' | grep -E '^debian-13-standard_.*_amd64' | sort -V | tail -1 || true)
    [[ -n "$name" ]] || die "Nie znaleziono szablonu Debian 13"
    pveam download "$store" "$name" >/dev/null
    TEMPLATE="$store:vztmpl/$name"
  fi
  msg_ok "Szablon: ${TEMPLATE##*/}"
}

ask_account() {  # login i hasło do panelu -> LOGIN, PASSWORD
  local again
  while true; do
    LOGIN=$(ask_input "Konto do panelu" "Login:" "$LOGIN")
    PASSWORD=$(wt --title "Konto do panelu" --passwordbox "Hasło (co najmniej 8 znaków):" 10 70) || die "Anulowano"
    again=$(wt --title "Konto do panelu" --passwordbox "Powtórz hasło:" 10 70) || die "Anulowano"
    if [[ ! "$LOGIN" =~ ^[A-Za-z0-9._-]{1,32}$ ]]; then wt --msgbox "Login może mieć do 32 znaków: litery bez polskich znaków, cyfry, kropka, _ i -" 9 60
    elif [[ ${#PASSWORD} -lt 8 ]]; then wt --msgbox "Hasło jest za krótkie (co najmniej 8 znaków)." 8 60
    elif [[ "$PASSWORD" != "$again" ]]; then wt --msgbox "Hasła się różnią." 8 60
    else return 0; fi
  done
}

collect_settings() {
  CTID="${var_ctid:-$(pvesh get /cluster/nextid)}"; HN="${var_hostname:-spotify-player}"
  CPU="${var_cpu:-2}"; RAM="${var_ram:-3072}"; DISK="${var_disk:-12}"
  BRIDGE="${var_bridge:-vmbr0}"; NET="${var_net:-dhcp}"; GW="${var_gateway:-}"; ONBOOT="${var_onboot:-1}"

  if [[ "$NI" != 1 ]]; then
    local mode
    mode=$(wt --title "Ustawienia" --menu "Domyślne: ID $CTID, $CPU rdzenie, $RAM MiB RAM, $DISK GiB dysku, $BRIDGE, $NET" 13 74 2 \
      "domyslne" "Użyj ustawień domyślnych" "zaawansowane" "Ustaw wszystko samodzielnie") || die "Anulowano"
    if [[ "$mode" == zaawansowane ]]; then
      CTID=$(ask_input "ID" "ID kontenera:" "$CTID")
      HN=$(ask_input "Nazwa" "Nazwa hosta, widoczna też w Spotify:" "$HN")
      CPU=$(ask_input "Procesor" "Rdzenie (to także limit zużycia):" "$CPU")
      RAM=$(ask_input "RAM" "Pamięć RAM (MiB):" "$RAM")
      DISK=$(ask_input "Dysk" "Rozmiar dysku (GiB):" "$DISK")
      BRIDGE=$(ask_input "Sieć" "Mostek sieciowy:" "$BRIDGE")
      NET=$(ask_input "Adres IP" "dhcp albo adres z maską, np. 192.168.1.50/24:" "$NET")
      if [[ "$NET" != dhcp ]]; then GW=$(ask_input "Brama" "Brama domyślna:" "$GW"); fi
      if whiptail --backtitle "$BT" --title "Autostart" --yesno "Uruchamiać kontener razem z serwerem?" 8 60; then ONBOOT=1; else ONBOOT=0; fi
    fi
  fi

  [[ "$CTID" =~ ^[0-9]+$ && "$CTID" -ge 100 ]] || die "Nieprawidłowe ID: $CTID"
  if pct status "$CTID" &>/dev/null || qm status "$CTID" &>/dev/null; then die "ID $CTID jest już zajęte"; fi
  [[ "$HN" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]] || die "Nieprawidłowa nazwa: $HN"
  [[ "$CPU" =~ ^[1-9][0-9]*$ ]] || die "Nieprawidłowa liczba rdzeni: $CPU"
  [[ "$RAM" =~ ^[0-9]+$ && "$RAM" -ge 1024 ]] || die "RAM: minimum 1024 MiB"
  [[ "$DISK" =~ ^[0-9]+$ && "$DISK" -ge 4 ]] || die "Dysk: minimum 4 GiB"
  [[ "$ONBOOT" =~ ^[01]$ ]] || die "var_onboot: 1 albo 0"
  ip link show "$BRIDGE" &>/dev/null || die "Mostek $BRIDGE nie istnieje"
  if [[ "$NET" != dhcp ]]; then
    [[ "$NET" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$ ]] || die "Nieprawidłowy adres: $NET"
    [[ "$GW" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "Przy stałym adresie podaj bramę"
  fi
  pick_storage
  pick_sound

  LOGIN="${var_login:-admin}"; PASSWORD="${var_password:-}"
  if [[ "$NI" != 1 && -z "$PASSWORD" ]]; then ask_account; fi
  [[ "$LOGIN" =~ ^[A-Za-z0-9._-]{1,32}$ ]] || die "Login: do 32 znaków, litery bez polskich znaków, cyfry, kropka, _ i -"
  [[ -z "$PASSWORD" || ${#PASSWORD} -ge 8 ]] || die "Hasło: co najmniej 8 znaków"

  if [[ "$NI" != 1 ]]; then
    whiptail --backtitle "$BT" --title "Podsumowanie" --yesno \
      "Utworzyć kontener?\n\n  ID: $CTID   Nazwa: $HN\n  Procesor: $CPU   RAM: $RAM MiB   Dysk: $STORAGE, $DISK GiB\n  Sieć: $BRIDGE, $NET\n  Wyjście dźwięku: $CARD,$DEV\n  Login do panelu: $LOGIN\n  Autostart: $([[ $ONBOOT == 1 ]] && echo tak || echo nie)" 16 70 || die "Anulowano"
  fi
}

wait_for_network() {
  local _
  for _ in $(seq 1 45); do
    pct exec "$1" -- getent hosts repository.spotify.com &>/dev/null && return 0
    sleep 1
  done
  die "Kontener $1 nie ma dostępu do internetu"
}

fetch_source() {
  [[ -z "$ROOT_DIR" || ! -f "$ROOT_DIR/install/install.sh" ]] || return 0
  msg_info "Pobieranie najnowszej wersji z github.com/$REPO"
  COMMIT=$(curl -fsS --retry 2 -m 30 "https://github.com/$REPO.git/info/refs?service=git-upload-pack" | tr -d '\000' \
    | sed -n 's#^[0-9a-f]\{4\}\([0-9a-f]\{40\}\) refs/heads/main$#\1#p') || true
  [[ -n "$COMMIT" ]] || die "Nie mogę odczytać github.com/$REPO (brak sieci albo repozytorium jest prywatne)"
  WORK=$(mktemp -d)
  curl -fsSL --retry 2 -m 120 "https://github.com/$REPO/archive/$COMMIT.tar.gz" | tar -xz --strip-components=1 -C "$WORK" || die "Nie udało się pobrać plików"
  ROOT_DIR="$WORK"
  msg_ok "Pobrano wersję ${COMMIT:0:7}"
}

run_installer() {  # run_installer CTID install|update [karta] [urządzenie]
  local pkg commit="$COMMIT"
  pkg=$(mktemp)
  tar -C "$ROOT_DIR" -czf "$pkg" --owner=0 --group=0 ct install files README.md
  # Znany commit tylko z czystego repozytorium; bez niego kontener pobierze najnowszą wersję przy pierwszej aktualizacji.
  if [[ -d "$ROOT_DIR/.git" ]] && command -v git >/dev/null && [[ -z "$(git -C "$ROOT_DIR" status --porcelain 2>/dev/null || echo brudne)" ]]; then
    commit=$(git -C "$ROOT_DIR" rev-parse HEAD 2>/dev/null || true)
  fi
  pct push "$1" "$pkg" /root/spotify-player.tar.gz
  rm -f "$pkg"
  pct exec "$1" -- sh -c 'rm -rf /opt/spotify-player && mkdir -p /opt/spotify-player /var/lib/spotify-player && tar -xzf /root/spotify-player.tar.gz -C /opt/spotify-player && rm -f /root/spotify-player.tar.gz'
  pct exec "$1" -- env LC_ALL=C.UTF-8 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    CARD="${3:-}" DEV="${4:-}" bash /opt/spotify-player/install/install.sh "$2"
  pct exec "$1" -- sh -c 'if [ -n "$1" ]; then echo "$1" > /var/lib/spotify-player/commit; else rm -f /var/lib/spotify-player/commit; fi' sh "$commit"
}

do_install() {
  collect_settings
  ensure_template
  local net="name=eth0,bridge=$BRIDGE,ip=$NET"
  [[ "$NET" != dhcp ]] && net+=",gw=$GW"
  msg_info "Tworzenie kontenera $CTID"
  pct create "$CTID" "$TEMPLATE" --hostname "$HN" --cores "$CPU" --cpulimit "$CPU" --cpuunits 50 \
    --memory "$RAM" --swap 512 --rootfs "$STORAGE:$DISK" --net0 "$net" \
    --unprivileged 1 --features nesting=1 --onboot "$ONBOOT" --ostype debian --timezone host \
    --tags "$TAG" --description "Spotify Player: oficjalna aplikacja Spotify jako głośnik Connect. Polecenia: player, spotify-podglad, update." \
    --dev0 "/dev/snd/controlC$CARD,gid=29,mode=0660" \
    --dev1 "/dev/snd/pcmC${CARD}D${DEV}p,gid=29,mode=0660" \
    --dev2 "/dev/snd/timer,gid=29,mode=0660" >/dev/null
  CREATED="$CTID"
  msg_ok "Utworzono kontener $CTID"
  msg_info "Uruchamianie i łączenie z siecią"
  pct start "$CTID"
  wait_for_network "$CTID"
  msg_ok "Sieć działa"
  run_installer "$CTID" install "$CARD" "$DEV"
  if [[ -n "$PASSWORD" ]]; then  # przez wejście, a nie argumenty, żeby hasła nie było na liście procesów
    printf '%s\n%s\n' "$LOGIN" "$PASSWORD" | pct exec "$CTID" -- env LC_ALL=C.UTF-8 player password >/dev/null
    msg_ok "Konto do panelu: $LOGIN"
  fi
  CREATED=""
  printf '\n %s%s gotowy!%s\n' "$GN" "$APP" "$CL"
  printf ' Zaloguj się do Spotify: %spct exec %s -- spotify-podglad%s\n' "$BD" "$CTID" "$CL"
  printf ' Potem puść coś:         %spct exec %s -- player play "link ze Spotify"%s\n' "$BD" "$CTID" "$CL"
  printf ' Panel:                  %shttp://%s:8080%s\n' "$BD" "$(pct exec "$CTID" -- hostname -I | awk '{print $1}')" "$CL"
  if [[ -n "$PASSWORD" ]]; then printf ' Login do panelu:        %s%s%s\n\n' "$BD" "$LOGIN" "$CL"
  else printf ' Ustaw konto do panelu:  %spct enter %s, potem: player password%s\n\n' "$BD" "$CTID" "$CL"; fi
}

our_cts() {
  local f
  for f in /etc/pve/lxc/*.conf; do
    [[ -f "$f" ]] && sed '/^\[/,$d' "$f" | grep -qE "^tags:[[:space:]]*(.*[;, ])?$TAG([;, ].*)?$" && basename "$f" .conf
  done
  return 0
}

do_update() {
  local ids items=() id
  ids=$(our_cts)
  [[ -n "$ids" ]] || die "Nie ma kontenera $APP"
  CTID="${1:-${var_ctid:-}}"
  if [[ -z "$CTID" ]]; then
    if [[ $(wc -l <<<"$ids") -eq 1 ]]; then CTID="$ids"
    elif [[ "$NI" == 1 ]]; then die "Jest kilka kontenerów, podaj ID"
    else
      for id in $ids; do items+=("$id" "$(awk '/^hostname:/ {print $2; exit}' "/etc/pve/lxc/$id.conf")"); done
      CTID=$(wt --title "Aktualizacja" --menu "Który kontener?" 15 60 6 "${items[@]}") || die "Anulowano"
    fi
  fi
  grep -qx -- "$CTID" <<<"$ids" || die "$CTID to nie jest kontener $APP"
  [[ "$(pct status "$CTID")" == *running* ]] || pct start "$CTID"
  wait_for_network "$CTID"
  run_installer "$CTID" update
  msg_ok "Zaktualizowano kontener $CTID. Logowanie i głośność zostały."
}

[[ $EUID -eq 0 ]] || die "Uruchom jako root"
command -v pct >/dev/null || die "Uruchom na hoście Proxmox VE. W konsoli kontenera wpisz: update"
[[ "$NI" == 1 || -t 0 ]] || die "Brak terminala. Ustaw NONINTERACTIVE=1"
header_info
fetch_source
case "${1:-}" in
  update) do_update "${2:-}" ;;
  "")
    if [[ "$NI" != 1 && -n "$(our_cts)" ]]; then
      action=$(wt --title "$APP" --menu "Taki kontener już istnieje. Co zrobić?" 12 60 2 \
        "aktualizuj" "Zaktualizuj istniejący" "zainstaluj" "Utwórz nowy") || die "Anulowano"
      if [[ "$action" == aktualizuj ]]; then do_update; exit 0; fi
    fi
    do_install ;;
  *) die "Nieznane polecenie: $1 (dostępne: update [CTID])" ;;
esac
