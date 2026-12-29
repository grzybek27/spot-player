# spotify-player

Kontener LXC dla Proxmoxa, w którym działa **oficjalna aplikacja Spotify** bez ekranu. Na liście urządzeń Spotify Connect widać go jak głośnik: sterujesz z telefonu, a muzyka gra z głośników podłączonych do serwera.

Kontener tylko odtwarza: nie nagrywa i nie zapisuje utworów do plików. Jedyne wyjście dźwięku to karta serwera.

## Wymagania

- Proxmox VE z kartą dźwiękową (`cat /proc/asound/cards`)
- konto Spotify; sterowanie przez Connect najlepiej działa z Premium
- głośniki w wyjściu audio serwera

## Instalacja

W konsoli hosta Proxmox, jako root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/grzybek27/spot-player/main/ct/spotify-player.sh)"
```

Okienka zapytają o ustawienia, magazyn i wyjście dźwięku. Bez okienek dopisz ustawienia na początku, np. `NONINTERACTIVE=1 var_cpu=2 var_sound=0,0 bash -c "$(curl ...)"`. Możesz też pobrać całe repozytorium i uruchomić `bash ct/spotify-player.sh`.

| Zmienna | Domyślnie | Znaczenie |
|---|---|---|
| `var_ctid` | pierwszy wolny | ID kontenera |
| `var_hostname` | `spotify-player` | nazwa, widoczna też w Spotify |
| `var_cpu` | `2` | rdzenie i limit zużycia procesora |
| `var_ram` | `3072` | RAM w MiB |
| `var_disk` | `12` | dysk w GiB |
| `var_storage` | magazyn z największą ilością miejsca | gdzie utworzyć dysk |
| `var_bridge` | `vmbr0` | mostek sieciowy |
| `var_login`, `var_password` | `admin`, brak | konto do panelu; hasło co najmniej 8 znaków |
| `var_net` | `dhcp` | albo stały adres, np. `192.168.1.50/24` |
| `var_gateway` | brak | brama, wymagana przy stałym adresie |
| `var_onboot` | `1` | uruchamianie razem z serwerem |
| `var_sound` | pierwsze wyjście | karta i urządzenie z `cat /proc/asound/pcm` |

## Panel

`http://<adres kontenera>:8080` pokazuje, co teraz gra. Podgląd widzi każdy w sieci domowej, a sterowanie i **Ustawienia** wymagają zalogowania (raz na 12 godzin). Żeby coś puścić, wklej link ze Spotify i kliknij **Play**. Play bez linku puszcza bieżący utwór od początku. Login i hasło podajesz w okienku przy instalacji, a zmienisz je poleceniem `player password` w konsoli kontenera. Połączenie nie jest szyfrowane, więc nie wystawiaj panelu do internetu.

Obok jest **kolejka** utworów z przerwą między nimi, np. na przygotowanie się do kolejnego układu tanecznego. Taka sama przerwa jest też po utworach puszczonych na ten odtwarzacz z telefonu (można to wyłączyć w Ustawieniach). W przerwie widać odliczanie; można je zatrzymać albo zacząć od razu. Długość przerwy (domyślnie 5 s, do 10 minut) zmienisz w Ustawieniach. Do kolejki wkleisz kilka linków naraz: do utworów, playlist i albumów dowolnej długości. Listę dłuższej lub prywatnej playlisty panel kopiuje z aplikacji Spotify w kontenerze, co trwa kilkanaście sekund.

Nad kolejką widać, ile potrwa cała próba razem z przerwami i o której się skończy. Utwory w kolejce przestawisz i potasujesz, a pasek postępu przewija utwór. Pod kolejką są: **Zaplanuj start kolejki** (raz albo co tydzień; kolejka przechodzi do planu i rusza sama), **Zatrzymaj muzykę** (o godzinie albo po bieżącym utworze) i **Ostatnio grane**. W Ustawieniach ustalisz też godziny, w których muzyka może grać, i włączysz sygnał: trzy krótkie dźwięki 3, 2 i 1 s przed startem utworu.

Przenikanie utworów (Crossfade) w Spotify jest domyślnie wyłączane przy każdym uruchomieniu. Tryb „Mix” playlisty jest zapisany w samej playliście i trzeba go wyłączyć w niej; kolejka go omija, bo puszcza każdy utwór osobno.

W Ustawieniach nadasz odtwarzaczowi nazwę, pod którą widać go na liście urządzeń Spotify. W Ustawieniach przełączysz też wyjście dźwięku: głośniki z tyłu serwera, słuchawki z przodu albo oba naraz. Panel pokazuje, które gniazdo jest zajęte. HDMI wybiera się przy instalacji.

Tam też wybierzesz jakość, także bezstratną (wymaga Premium). Dźwięk idzie na kartę w 44,1 kHz i 32 bitach, więc nie traci jakości po drodze.

## Aktualizacja

Kontener pobiera nowe wersje z tego repozytorium. W panelu, w Ustawieniach, włączysz automatyczne aktualizacje (co noc między 4:00 a 4:30, chyba że gra muzyka) albo klikniesz „Aktualizuj teraz”. Domyślnie są wyłączone. Jeśli nowa wersja się nie zainstaluje, wraca poprzednia.

| Polecenie w kontenerze | Działanie |
|---|---|
| `update` | nowa wersja z repozytorium oraz pakiety systemu i Spotify |
| `update --check` | tylko sprawdza |
| `update --log` | przebieg ostatnich aktualizacji |

Z hosta: polecenie instalacji z dopiskiem `-- update <ID>`. Logowanie, hasło i głośność zostają.

Inne repozytorium ustawisz wpisem `REPO=właściciel/nazwa` w `/etc/spotify-player.conf`. Jeśli jest prywatne, dodaj w nim klucz z `update --key` (Settings → Deploy keys, bez „Allow write access”).

## Logowanie

```bash
pct exec <ID> -- spotify-podglad
```

Polecenie wypisze adres i jednorazowo wylosowane hasło. Otwórz adres w przeglądarce, wpisz hasło i zeskanuj telefonem kod QR z okna Spotify. Podgląd wyłącza się po 30 minutach albo od razu poleceniem `spotify-podglad stop`.

Połączenie z podglądem nie jest szyfrowane. Używaj go tylko w sieci domowej.

## Sterowanie z konsoli

W konsoli kontenera w panelu Proxmoxa, która loguje się sama (z hosta: `pct exec <ID> -- player ...`):

```bash
player play "https://open.spotify.com/track/ID"      # tylko ten utwór, potem koniec
player play "https://open.spotify.com/playlist/ID"   # cała playlista (tak samo album i wykonawca)
player pause
player play      # ten sam utwór od początku
player resume    # wznawia od miejsca zatrzymania
player next
player prev
player status    # utwór, czas, kolejka, dźwięk, usługi i wersje
player status --json   # to samo dla programów
```

### Synchronizacja z ekranami i innymi urządzeniami

`player status --json` i `http://<adres kontenera>:8080/api/now` (bez logowania) podają te same dane. Czasy to sekundy od 1970 r. (UTC), z ułamkami:

| Pole | Znaczenie |
|---|---|
| `time` | zegar kontenera w chwili odpowiedzi; odejmij go od pozostałych czasów, a różnica zegarów urządzeń nie będzie miała znaczenia |
| `queue.state` | `playing`, `break` (przerwa, trwa odliczanie) albo `idle` |
| `queue.starts_at` | kiedy ruszy następny utwór; `null` poza przerwą i przy zatrzymanym odliczaniu |
| `queue.signal_at` | kiedy zabrzmi pierwszy sygnał; `null`, gdy sygnał jest wyłączony |
| `queue.time_left`, `queue.ends_at` | ile sekund zostało do końca kolejki z przerwami i kiedy to będzie; `ends_at` to `null`, gdy kolejka nie gra |
| `queue.unknown` | ile utworów nie ma znanego czasu, więc nie są doliczone |
| `track_ends_at` | kiedy skończy się bieżący utwór |
| `stop_at`, `plans[].next` | zaplanowane zatrzymanie i starty |

Odpytuj nie częściej niż raz na sekundę. Muzyka rusza zwykle do pół sekundy po `starts_at`.

Link skopiujesz w Spotify przez „Udostępnij”. Polecenie steruje tym urządzeniem, które jest teraz aktywne na koncie. Jeśli muzyka włącza się na telefonie, wybierz w nim raz ten kontener na liście urządzeń.

## Obsługa

| Co | Polecenie (na hoście) |
|---|---|
| Stan | `pct exec <ID> -- systemctl status spotify-player` |
| Restart Spotify | `pct exec <ID> -- systemctl restart spotify-player` |
| Głośność karty (domyślnie 100%) | `pct exec <ID> -- sh -c "amixer -c0 sset Master 50% && alsactl store"` |
| Test głośników | `pct exec <ID> -- sh -c "systemctl stop spotify-player spotify-sound; speaker-test -c2 -t sine -l1; systemctl start spotify-player"` |
| Czy muzyka gra | w panelu przesuwa się czas utworu i widać „Dźwięk: karta serwera” |

## Gdy coś nie działa

- **Cisza:** sprawdź, czy karta pokazuje `RUNNING`, a potem głośność `Master` i gniazdo (zwykle zielone).
- **„Spotify nie może teraz tego odtworzyć” albo utwór stoi na 0:00:** aplikacja nie ma dostępu do dźwięku. Sprawdź `systemctl status spotify-sound`.
- **Karta zajęta:** wyjście może używać tylko jeden program naraz.
- **Nie widać urządzenia w telefonie:** zaloguj się na to samo konto i sprawdź podgląd okna.
- **Błąd odcisku klucza:** Spotify zmieniło klucz repozytorium. Sprawdź nowy na https://www.spotify.com/download/linux/ i popraw `KEY_ID` oraz `KEY_FPR` w `install/install.sh`.

Projekt nie jest powiązany ze Spotify. Aplikacja pochodzi z oficjalnego repozytorium Spotify i obowiązuje ją regulamin Spotify.
