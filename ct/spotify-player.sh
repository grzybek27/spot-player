#!/usr/bin/env bash
# Tworzy na hoście Proxmox kontener z oficjalną aplikacją Spotify jako głośnikiem Connect.
# Uruchom na hoście jako root: bash ct/spotify-player.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CTID="${CTID:-$(pvesh get /cluster/nextid)}"
CT_NAME="${CT_NAME:-spotify-player}"
CORES="${CORES:-2}"
MEMORY="${MEMORY:-3072}"
DISK="${DISK:-12}"
BRIDGE="${BRIDGE:-vmbr0}"
CARD="${CARD:-0}"
ONBOOT="${ONBOOT:-0}"
STORAGE="${STORAGE:-}"
TEMPLATE="${TEMPLATE:-}"

die() { echo "Błąd: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "uruchom jako root na hoście Proxmox"
command -v pct >/dev/null || die "to nie jest host Proxmox"
[ -f "$HERE/install/install.sh" ] || die "brak install/install.sh"
if pct status "$CTID" >/dev/null 2>&1 || qm status "$CTID" >/dev/null 2>&1; then
  die "ID $CTID jest zajęte"
fi
for d in "controlC$CARD" "pcmC${CARD}D0p" timer; do
  [ -e "/dev/snd/$d" ] || die "brak /dev/snd/$d (karty: cat /proc/asound/cards, potem CARD=numer)"
done

if [ -z "$STORAGE" ]; then
  STORAGE="$(pvesm status --content rootdir | awk 'NR>1 && $3=="active" {print $6, $1}' | sort -rn | awk 'NR==1 {print $2}')"
fi
[ -n "$STORAGE" ] || die "nie znalazłem magazynu na dysk kontenera, podaj STORAGE=nazwa"

if [ -z "$TEMPLATE" ]; then
  TEMPLATE="$(pveam list local | awk '/debian-13-standard/ {print $1}' | sort -V | tail -1)"
fi
if [ -z "$TEMPLATE" ]; then
  pveam update >/dev/null
  NAME="$(pveam available --section system | awk '/debian-13-standard/ {print $2}' | sort -V | tail -1)"
  [ -n "$NAME" ] || die "nie znalazłem szablonu Debian 13"
  pveam download local "$NAME"
  TEMPLATE="local:vztmpl/$NAME"
fi

echo "Tworzę kontener $CTID ($CT_NAME) na magazynie $STORAGE"
pct create "$CTID" "$TEMPLATE" \
  --hostname "$CT_NAME" --cores "$CORES" --cpulimit "$CORES" --cpuunits 50 \
  --memory "$MEMORY" --swap 512 --rootfs "$STORAGE:$DISK" \
  --unprivileged 1 --features nesting=1 \
  --net0 "name=eth0,bridge=$BRIDGE,ip=dhcp" --onboot "$ONBOOT" --tags spotify-player \
  --dev0 "/dev/snd/controlC$CARD,gid=29,mode=0660" \
  --dev1 "/dev/snd/pcmC${CARD}D0p,gid=29,mode=0660" \
  --dev2 "/dev/snd/timer,gid=29,mode=0660" >/dev/null
pct start "$CTID"

for _ in $(seq 1 30); do
  pct exec "$CTID" -- getent hosts repository.spotify.com >/dev/null 2>&1 && break
  sleep 2
done
pct exec "$CTID" -- getent hosts repository.spotify.com >/dev/null || die "kontener $CTID nie ma internetu"

pct push "$CTID" "$HERE/install/install.sh" /root/install.sh
pct exec "$CTID" -- env CARD="$CARD" bash /root/install.sh

echo
echo "Gotowe. Zaloguj się do Spotify:"
echo "  pct exec $CTID -- spotify-podglad"
