# spotify-player

Kontener LXC dla Proxmoxa, w którym działa **oficjalna aplikacja Spotify** bez ekranu. Na liście urządzeń Spotify Connect widać go jak głośnik: sterujesz z telefonu, a muzyka gra z głośników podłączonych do serwera.

Kontener tylko odtwarza. Nie nagrywa, nie zapisuje utworów do plików i nie ma wirtualnego wyjścia dźwięku.

## Wymagania

- Proxmox VE z kartą dźwiękową (`cat /proc/asound/cards`)
- konto Spotify; sterowanie przez Connect najlepiej działa z Premium
- głośniki w wyjściu audio serwera

## Instalacja

Repozytorium jest prywatne, więc najpierw skopiuj cały jego folder na hosta Proxmox (np. przez `git clone` z własnym tokenem albo `scp`). Potem w tym folderze, jako root:

```bash
bash ct/spotify-player.sh
```

Okienka zapytają o ustawienia, magazyn i wyjście dźwięku. Bez okienek:

```bash
NONINTERACTIVE=1 var_cpu=2 var_sound=0,0 bash ct/spotify-player.sh
```

| Zmienna | Domyślnie | Znaczenie |
|---|---|---|
| `var_ctid` | pierwszy wolny | ID kontenera |
| `var_hostname` | `spotify-player` | nazwa, widoczna też w Spotify |
| `var_cpu` | `2` | rdzenie i limit zużycia procesora |
| `var_ram` | `3072` | RAM w MiB |
| `var_disk` | `12` | dysk w GiB |
| `var_storage` | magazyn z największą ilością miejsca | gdzie utworzyć dysk |
| `var_bridge` | `vmbr0` | mostek sieciowy |
| `var_net` | `dhcp` | albo stały adres, np. `192.168.1.50/24` |
| `var_gateway` | brak | brama, wymagana przy stałym adresie |
| `var_onboot` | `1` | uruchamianie razem z serwerem |
| `var_sound` | pierwsze wyjście | karta i urządzenie z `cat /proc/asound/pcm` |

## Aktualizacja

- W konsoli kontenera: `update` aktualizuje Spotify i system.
- Na hoście: `bash ct/spotify-player.sh update <ID>` dodatkowo wgrywa nową wersję skryptów z tego folderu.

Logowanie i głośność zostają.

## Logowanie

```bash
pct exec <ID> -- spotify-podglad
```

Polecenie wypisze adres i jednorazowo wylosowane hasło. Otwórz adres w przeglądarce, wpisz hasło i zeskanuj telefonem kod QR z okna Spotify. Podgląd wyłącza się po 30 minutach albo od razu poleceniem `spotify-podglad stop`.

Połączenie z podglądem nie jest szyfrowane. Używaj go tylko w sieci domowej.

## Sterowanie z konsoli

W konsoli kontenera w panelu Proxmoxa, która loguje się sama (z hosta: `pct exec <ID> -- spotify-graj ...`):

```bash
spotify-graj "https://open.spotify.com/track/ID"   # utwór, album, playlista lub wykonawca
spotify-graj pauza
spotify-graj wznow
spotify-graj nastepny
spotify-graj poprzedni
spotify-graj co
```

Link skopiujesz w Spotify przez „Udostępnij”. Polecenie steruje tym urządzeniem, które jest teraz aktywne na koncie. Jeśli muzyka włącza się na telefonie, wybierz w nim raz ten kontener na liście urządzeń.

## Obsługa

| Co | Polecenie (na hoście) |
|---|---|
| Stan | `pct exec <ID> -- systemctl status spotify-player` |
| Restart Spotify | `pct exec <ID> -- systemctl restart spotify-player` |
| Głośność karty | `pct exec <ID> -- sh -c "amixer -c0 sset Master 80% && alsactl store"` |
| Test głośników | zatrzymaj `spotify-player`, potem `pct exec <ID> -- speaker-test -c2 -t sine -l1` |
| Czy dźwięk płynie | `cat /proc/asound/card0/pcm0p/sub0/status` (`RUNNING` podczas grania) |

## Gdy coś nie działa

- **Cisza:** sprawdź, czy karta pokazuje `RUNNING`, a potem głośność `Master` i gniazdo (zwykle zielone).
- **„Spotify nie może teraz tego odtworzyć” albo propozycja importu pliku:** aplikacja nie ma dostępu do dźwięku. Sprawdź, czy jest zainstalowany pakiet `apulse` i czy żaden inny program nie zajmuje karty.
- **Karta zajęta:** wyjście może używać tylko jeden program naraz.
- **Nie widać urządzenia w telefonie:** zaloguj się na to samo konto i sprawdź podgląd okna.
- **Błąd odcisku klucza:** Spotify zmieniło klucz repozytorium. Sprawdź nowy na https://www.spotify.com/download/linux/ i popraw `KEY_ID` oraz `KEY_FPR` w `install/install.sh`.

Projekt nie jest powiązany ze Spotify. Aplikacja pochodzi z oficjalnego repozytorium Spotify i obowiązuje ją regulamin Spotify.
