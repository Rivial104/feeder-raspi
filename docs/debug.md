# Debug: strona nie działa po zmianie nazwy hosta na `feeder` (rozwiązane, 2026-12-12)

**Rozwiązanie:** ponowne wystawienie strony na Raspi (`sudo tailscale serve reset`, potem
`sudo tailscale serve --bg 8080`), patrz krok 2 procedury niżej. Strona działa pod
`https://feeder.tail4f50ea.ts.net`. Nazwę w skryptach i dokumentacji zmieniono, a w
`docs/architecture.md` (§9) dopisano uwagę o zmianie nazwy maszyny.

## Objawy

- Nazwa Raspi zmieniona z `adhms-uav1` na `feeder` (hostname + Tailscale). W panelu Tailscale
  maszyna widnieje już jako `feeder`.
- Strona `https://feeder.tail4f50ea.ts.net` nie działa. Stary adres
  (`adhms-uav1.tail4f50ea.ts.net`) też nie, bo przestał się rozwiązywać.

## Ustalone fakty (z laptopa, WSL, 2026-12-12)

| Obszar | Wynik | Źródło |
|---|---|---|
| DNS | `feeder.tail4f50ea.ts.net` → `100.104.201.73` | `getent hosts feeder` |
| Sieć | ping `100.104.201.73`: 0% strat, 1–5 ms | `ping` |
| HTTPS | `curl https://feeder.tail4f50ea.ts.net/` → `tlsv1 alert internal error`: serwer zrywa handshake TLS, zanim dojdzie do HTTP | `curl` |
| SSH | `Host key verification failed`: w `known_hosts` laptopa nie ma wpisu dla nowej nazwy; to nie błąd Raspi | `ssh` |
| Tailscale w WSL | `Logged out`; ruch idzie przez Tailscale na Windows | `tailscale status` |

Ping i handshake TLS docierają do Raspi, więc sieć i ACL przepuszczają ruch. Problem leży w
`tailscale serve` na Raspi.

## Hipoteza

`tailscale serve` zapisuje konfigurację HTTPS pod pełną nazwą DNS maszyny, np.
`"Web": {"adhms-uav1.tail4f50ea.ts.net:443": ...}`. Po zmianie nazwy przeglądarka łączy się z SNI
`feeder.tail4f50ea.ts.net`. Dla tej nazwy nie ma wpisu w konfiguracji, więc `tailscaled` zrywa
handshake (`internal error`). Aplikacja na `127.0.0.1:8080` najpewniej działa normalnie.

Mniej prawdopodobne:
- certyfikat dla nowej nazwy jeszcze się nie wystawił (Let's Encrypt; pierwsze wystawienie trwa
  kilkanaście sekund, przy limitach dłużej);
- usługa `feeder` nie wstała po restarcie (wtedy byłby błąd 502, a nie błąd TLS).

## Procedura na Raspi

### 1. Diagnoza (przed zmianami)

```bash
hostname; grep 127.0.1.1 /etc/hosts
tailscale status --self --peers=false
tailscale serve status
tailscale serve status --json
systemctl is-active feeder
curl -m 5 -s localhost:8080/api/health; echo "  [curl exit $?]"
curl -m 30 -sS -o /dev/null -w "%{http_code}\n" https://feeder.tail4f50ea.ts.net/api/health
```

| Wynik | Wniosek |
|---|---|
| w `serve status --json` klucz `adhms-uav1.tail4f50ea.ts.net:443` | hipoteza potwierdzona, przejdź do kroku 2 |
| w `serve status --json` klucz `feeder.tail4f50ea.ts.net:443` | konfiguracja jest dobra; problem z certyfikatem, przejdź do kroku 3 |
| `curl localhost:8080` nie zwraca `{"status":"ok",...}` | usługa nie działa: `journalctl -u feeder -b --no-pager \| tail -50` |
| w `/etc/hosts` nadal `127.0.1.1 adhms-uav1` | zmienić na `127.0.1.1 feeder` (inaczej `sudo` wypisuje `unable to resolve host`) |

### 2. Naprawa: ponowne wystawienie strony

```bash
sudo tailscale serve reset
sudo tailscale serve --bg 8080
tailscale serve status        # oczekiwane: https://feeder.tail4f50ea.ts.net → http://127.0.0.1:8080
curl -m 60 -sS https://feeder.tail4f50ea.ts.net/api/health
```

Pierwsze zapytanie może trwać dłużej, bo w tym czasie wystawia się certyfikat.

### 3. Jeśli nadal `internal error`: certyfikat

```bash
cd /tmp && sudo tailscale cert feeder.tail4f50ea.ts.net    # pokaże błąd wystawienia, jeśli jest
sudo rm -f /tmp/feeder.tail4f50ea.ts.net.{crt,key}
journalctl -u tailscaled --since "15 min ago" --no-pager | grep -iE "cert|acme|serve"
```

### 4. SSH z laptopa

Pierwsze `ssh rivial@feeder` zapyta o fingerprint. Klucz hosta się nie zmienił, więc można
bezpiecznie potwierdzić. Stare wpisy usuwa `ssh-keygen -R adhms-uav1`.

## Po naprawie

- Zmienić nazwę w repo: `tools/export_yolo.sh` (domyślny `PI_HOST`), `docs/hardware-test.md`.
- Dopisać w `docs/architecture.md` (§9): po zmianie nazwy maszyny trzeba ponownie uruchomić
  `tailscale serve reset` i `tailscale serve --bg 8080`.
- Zaktualizować zakładki i skrót na telefonie (nowy adres).

## Otwarte pytania

- [ ] Pod jaką nazwą `tailscale serve status --json` trzyma konfigurację?
- [ ] Czy po `serve reset` + `serve --bg 8080` strona działa z PC i z telefonu?
- [ ] Czy `/etc/hosts` ma nową nazwę?

---

# Debug: strona przestaje odpowiadać po pewnym czasie (rozwiązane, 2026-12-12)

## Przyczyna (ustalona 2026-12-12, 01:10)

Błąd w kodzie przeglądarki, nie w serwerze ani w sieci. W `src/feeder/web/static/js/camera.js`
metoda `CameraView._build()` używała `onGallery`, czyli parametru konstruktora, który w tej
metodzie nie istnieje (`this.galleryBtn.hidden = !onGallery`, od `6b1dc87`; to samo dla
`birdsBtn` w `654057e`). Przy ładowaniu strony leciał
`Uncaught ReferenceError: onGallery is not defined` (konsola przeglądarki, F12), `main.js`
zatrzymywał się przed `socket.connect()`, więc strona nigdy nie otwierała WebSocketu i stała na
„connecting”. Serwer w tym czasie działał poprawnie (patrz pomiar niżej: zero połączeń na 8080).

„Działało, potem przestało”: karta otwarta przed wdrożeniem miała w pamięci stary JS i po
restarcie usługi sama się łączyła ponownie; problem pojawiał się dopiero po przeładowaniu strony
(albo otwarciu jej na innym urządzeniu).

**Poprawka:** `!this._onGallery` w obu miejscach oraz test
`test_constructor_options_not_used_outside_constructor` w `tests/web/test_frontend.py`.

**Wniosek na przyszłość:** przy „connecting” najpierw konsola przeglądarki (F12 → Console),
potem `ss -tn state established '( sport = :8080 )'` na Raspi: zero połączeń przy działającym
`/api/health` oznacza, że problem leży po stronie klienta.

Dalsza część to zapis śledztwa (hipotezy 1 i 2 okazały się błędne).

## Objawy

- Strona (na PC i na telefonie, przez Tailscale) wisi na **„connecting”**: brak obrazu z kamery,
  brak stanu STM, terminal nie odpowiada.
- Zaczęło się po wdrożeniu kroku 10.2 (detektor YOLO, commit `654057e`). Po instalacji wszystko
  działało przez chwilę, w galerii były widoczne detekcje, potem strona przestała odpowiadać.
- Użytkownik zrestartował Raspi. Po restarcie usługa startuje poprawnie, ale problem wraca.

## Ustalone fakty

| Obszar | Wynik | Źródło |
|---|---|---|
| Sprzęt po restarcie | 47 °C, `throttled=0x0`, zasilanie 5,19 V, RAM 0,8/7,9 GB, dysk 26% | `vcgencmd`, `free`, `df` |
| Restart Raspi | twardy (odcięcie zasilania): `EXT4-fs: orphan cleanup` w dmesg | `dmesg` |
| Start usługi | wszystkie usługi wstają: STM `connected`, `detector ready: onnx:yolo11n.onnx`, kamera, `web UI on http://127.0.0.1:8080` | `journalctl -u feeder` |
| Praca usługi | proces z 00:35 działał bez błędów do ręcznego restartu o 00:39; ostatni wpis przed restartem: `TIME_SYNC 00:36:39: ACK` | `journalctl -u feeder` |
| Błędy w logu | brak `WARNING`/`ERROR`/`Traceback` | `journalctl -u feeder` |
| Biblioteki | numpy 2.2.4 (z apt, `/usr/lib/python3/dist-packages`), onnxruntime 1.32.0; oba się importują | `python -c` w `/opt/feeder/venv` |
| Model | `/var/lib/feeder/models/yolo11n.onnx`, 10,7 MB, właściciel `feeder` | `ls -l` |
| Migracja `captures.db` (10.1 → 10.2) | odtworzona lokalnie na bazie ze starego kodu: działa, nic nie ginie | test na PC |
| Tailscale | połączenie bezpośrednie (`direct 192.168.1.182`), `tailscale ping` 5 ms | `tailscale status` / `ping` na PC |
| DNS na PC (Windows) | `nslookup` pyta router (192.168.1.1), który nie zna `*.ts.net`; wcześniej na PC strona działała „raz tak, raz nie” | `nslookup` |

**Pomiar w czasie zawieszenia (2026-12-12, 01:03, strona na PC wisi na „connecting”):**
`curl localhost:8080/api/health` → `{"status":"ok","link":"connected"}` w 2 ms; `/ws` odpowiada
`101 Switching Protocols` zarówno lokalnie, jak i przez `https://adhms-uav1.tail4f50ea.ts.net/ws`
(z samego Raspi); `tailscale serve status` pokazuje proxy `/ → 127.0.0.1:8080`; PC w
`tailscale status` jako `active; direct`; brak `event loop blocked` w logu; **zero połączeń TCP na
port 8080** (`ss`). Aplikacja i Tailscale Serve działają, a przeglądarka w ogóle nie dochodzi do
Raspi. Wskazuje to na hipotezę 2 (po stronie klienta: adres w karcie, tunel SSH, DNS).

## Hipotezy

### 1. Zablokowana pętla asyncio w aplikacji (najbardziej prawdopodobna, jeśli `curl` na Raspi nie odpowiada)

Serwer WWW, WebSocket, heartbeat i watchdog łącza z STM działają w jednej pętli asyncio. Gdy pętla
stoi, proces żyje, wątki kamery, zdjęć i tagowania działają dalej, ale nic nie trafia do logu, bo
logujące kawałki też są w pętli. To pasuje do „działało, potem przestało, w logu cisza”.

Kandydaci, do potwierdzenia stosami wątków:
- **Blokada `CaptureStore` (`threading.RLock`)** w `src/feeder/vision/store.py`. Pętla bierze ją
  synchronicznie przy każdym STATUS (~1/s) dla każdego klienta WebSocket, w łańcuchu
  `WebContext.state()` → `CaptureService.stats()` → `CaptureStore.stats()` i `label_counts()`,
  oraz w handlerach `/api/captures` i `/captures/<id>.jpg`. Te same blokadę trzymają wątki
  `capture` (`add()`: zapis plików na kartę SD + retencja) i `tagger` (`set_detections()`). Długi
  zapis na kartę SD przy trzymanej blokadzie wstrzymałby pętlę. Nowe w 10.2: `stats()` z
  `label_counts()` i drugi wątek piszący (`tagger`).
- **`SystemClock.is_synchronized()`** (`src/feeder/domain/clock.py`): gdy nie ma pliku
  `/run/systemd/timesync/synchronized`, uruchamia `timedatectl` synchronicznie (cache 30 s,
  timeout 2 s). To mogłoby dawać krótkie przycięcia, ale nie trwałe zawieszenie.
- **Wywołania C bez zwalniania GIL** (dekodowanie/kodowanie JPEG w `simplejpeg`, numpy w
  detektorze) w wątkach `capture`/`tagger` przy dużej liczbie zdarzeń nocą (szum ov5647 w
  ciemności, `active_hours = ""`). Bardziej spowolnienie niż trwałe zawieszenie.

### 2. Problem z siecią lub Tailscale Serve (jeśli `curl` na Raspi odpowiada)

- **`tailscale serve`:** konfiguracja `--bg` powinna przetrwać restart, ale tego nie sprawdzono
  (`tailscale serve status`).
- **DNS na PC:** przeglądarka z „bezpiecznym DNS” (DoH) omija DNS Tailscale. Ta przyczyna nie
  tłumaczy jednak problemu na telefonie.

### Odrzucone lub mało prawdopodobne

- **Crash procesu przez `onnxruntime`/numpy:** proces działał minuty bez restartów, a `systemctl
  status` nie pokazywał pętli restartów.
- **Przegrzanie lub zasilanie:** brak dowodów. Uwaga: `get_throttled` sprawdzono dopiero po
  restarcie, a licznik zeruje się przy starcie.
- **Zawieszenie całego Raspi:** SSH działało w czasie, gdy strona wisiała.

## Narzędzia diagnostyczne (od commitu `6fc477b`)

- **`LoopWatchdog`** (`src/feeder/core/watchdog.py`): wątek co 1 s sprawdza, czy pętla
  odpowiada. Po 5 s bez odpowiedzi loguje
  `ERROR ... event loop blocked for X s ... stacks of all threads follow` i zrzuca stosy
  wszystkich wątków (`faulthandler`) do journala. Po powrocie pętli loguje
  `event loop responsive again after X s`.
- **`SIGUSR1`:** zrzut stosów na żądanie: `sudo systemctl kill -s SIGUSR1 feeder`.
- **`faulthandler.enable()`:** stosy w logu przy twardym crashu (np. segfault w bibliotece C).

## Procedura przy następnym zawieszeniu

Wymaga wersji co najmniej `6fc477b` na Raspi:
`cd ~/repos/feeder-raspi && git pull && sudo ./deploy/install.sh`.

Gdy strona wisi na „connecting”, na Raspi:

```bash
curl -m 5 -s localhost:8080/api/health; echo "  [curl exit $?]"
tailscale serve status
sudo systemctl kill -s SIGUSR1 feeder
sleep 1
journalctl -u feeder --since "30 min ago" --no-pager | grep -vE "V4L2|picamera2" > ~/stuck.txt
{ vcgencmd measure_temp; vcgencmd get_throttled; uptime; } >> ~/stuck.txt
wc -l ~/stuck.txt
```

Doraźnie działanie przywraca `sudo systemctl restart feeder`.

### Jak czytać wynik

| Wynik | Wniosek | Dalej |
|---|---|---|
| `curl` zwraca `{"status":"ok",...}` | aplikacja odpowiada, problem w sieci / Tailscale / DNS | `tailscale serve status`, test z telefonu przez sieć komórkową, DNS na PC |
| `curl` timeout (exit 28), w logu `event loop blocked` | pętla stoi | w stosie wątku głównego (`Thread ... MainThread` / ostatni `File ...`) widać, na czym czeka; jeśli na blokadzie w `store.py`, szukać wątku `capture`/`tagger`, który ją trzyma, i jego bieżącej linii |
| `curl` timeout, **brak** `event loop blocked` | pętla działa, a serwer nie odpowiada (uvicorn / limit połączeń) | stosy z `SIGUSR1`, liczba połączeń: `ss -tnp \| grep 8080 \| wc -l` |
| `get_throttled` ≠ `0x0` | dławienie lub niedonapięcie od startu | chłodzenie, zasilacz 27 W |

### Zawężanie przyczyny (bisekcja)

Jeśli stosy nie wystarczą, wyłączać po kolei nowe elementy w `/etc/feeder/feeder.toml`
(po każdej zmianie `sudo systemctl restart feeder` i obserwacja przez kilka godzin):

1. `[detector]` `enabled = false`: bez tagowania (wątek `tagger`, `onnxruntime`);
2. `[capture]` `enabled = false`: bez wykrywania ruchu i zapisu zdjęć.

Jeśli problem znika po kroku 1, przyczyna leży w kroku 10.2; jeśli dopiero po kroku 2, w 10.1.

## Przygotowanie (raz)

- **Trwały journal**, żeby logi przetrwały twardy restart:
  ```bash
  sudo mkdir -p /var/log/journal
  sudo systemd-tmpfiles --create --prefix /var/log/journal
  sudo systemctl restart systemd-journald
  ```
  Logi poprzedniego uruchomienia: `journalctl -b -1 -u feeder`.
- **Alternatywa dla stosów:** `sudo /opt/feeder/venv/bin/pip install py-spy`, potem
  `sudo /opt/feeder/venv/bin/py-spy dump --pid $(systemctl show -p MainPID --value feeder)`.

## Otwarte pytania

- [x] Czy w czasie zawieszenia `curl localhost:8080/api/health` na Raspi odpowiada? **Tak** (01:03).
- [x] Wynik `tailscale serve status` po restarcie Raspi: proxy `/ → http://127.0.0.1:8080`, przetrwało.
- [x] Czy w logu pojawia się `event loop blocked` (od wersji `6fc477b`)? Nie (do 01:03).
- [ ] Jaki adres jest w pasku przeglądarki, gdy strona wisi, i czy `/api/health` pod tym adresem odpowiada?
- [ ] Czy włączono trwały journal?
- [ ] Chłodzenie (Active Cooler?) i model zasilacza.
