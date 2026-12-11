# Test na sprzęcie: Raspberry Pi 5 + STM32 + kamera CSI

Instrukcja do sprawdzenia aplikacji na prawdziwym sprzęcie. Najpierw uruchomienie ręczne
(punkty 1–7), na końcu instalacja jako usługa systemd i dostęp przez Tailscale (punkt 8).

Wyniki, które warto mi odesłać, są oznaczone **[odeślij]**.

---

## 1. Podłączenie

| STM32 | Raspberry Pi 5 |
|---|---|
| PA9 (TX) | GPIO15 / RXD, pin 10 |
| PA10 (RX) | GPIO14 / TXD, pin 8 |
| GND | GND, np. pin 6 |

Kamera CSI w złączu CAM/DISP 0 (taśma 22-pin po stronie Pi).

## 2. Konfiguracja systemu (raz)

```bash
sudo raspi-config
#   Interface Options → Serial Port
#   "login shell over serial?"  → No
#   "serial port hardware enabled?" → Yes

sudo nano /boot/firmware/config.txt
#   dopisz na końcu:   dtparam=uart0=on

sudo timedatectl set-timezone Europe/Warsaw
sudo reboot
```

Po restarcie:

```bash
ls -l /dev/ttyAMA0 /dev/serial*     # /dev/ttyAMA0 musi istnieć
groups                              # musi być "dialout" i "video"
timedatectl                         # "System clock synchronized: yes"
rpicam-hello --list-cameras         # kamera wykryta
rpicam-still -o ~/test.jpg          # zdjęcie testowe z narzędzi systemowych
```

**[odeślij]** wynik `ls -l /dev/ttyAMA0 /dev/serial*`: na Pi 5 `serial0` może wskazywać złącze debug
(`ttyAMA10`), dlatego aplikacja używa wprost `/dev/ttyAMA0`.

## 3. Instalacja aplikacji

```bash
sudo apt install -y git python3-venv python3-picamera2
git clone https://github.com/Rivial104/feeder-raspi.git ~/feeder-raspi
cd ~/feeder-raspi
python3 -m venv --system-site-packages .venv   # widzi Picamera2, numpy i simplejpeg z apt
.venv/bin/pip install -e .                     # BEZ [dev] i [camera]: numpy ma zostać z apt
.venv/bin/python -c "import picamera2, numpy, simplejpeg, fastapi; print('ok')"
```

## 4. Test pętli zwrotnej UART (bez STM)

Odłącz STM, zewrzyj zworką GPIO14 (pin 8) z GPIO15 (pin 10):

```bash
.venv/bin/python -c "import serial; s=serial.Serial('/dev/ttyAMA0', 57600, timeout=1); s.write(b'feeder'); print(s.read(6))"
```

Oczekiwane: `b'feeder'`. Pusty wynik `b''` oznacza zły port albo nadal włączoną konsolę na UART.
Potem zdejmij zworkę i podłącz STM.

## 5. Uruchomienie

Plik `~/feeder.toml`:

```toml
[serial]
port = "/dev/ttyAMA0"

[web]
host = "0.0.0.0"   # tylko na czas testów: strona dostępna z LAN pod http://<ip-raspi>:8080
port = 8080

[storage]
data_dir = "/home/<twoj-uzytkownik>/feeder-data"
```

Najpierw autodiagnostyka: sprawdza konfigurację rozruchu, port, odbiór STATUS od STM, NTP i kamerę,
a przy każdym błędzie podpowiada, co poprawić:

```bash
cd ~/feeder-raspi
.venv/bin/python -m feeder --check --config ~/feeder.toml
```

**[odeślij]** wynik `--check`. Gdy wszystko jest `OK`, uruchom aplikację:

```bash
.venv/bin/python -m feeder --config ~/feeder.toml --repl
```

Logi lecą na ekran, a pod nimi działa terminal `feeder>` (to samo co na stronie). `help` pokazuje komendy.
W przeglądarce na PC: `http://<ip-raspi>:8080` (pełny interfejs), `/stream.mjpg` (sam podgląd), `/snapshot.jpg`.

## 6. Lista kontrolna: STM

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 1 | Start aplikacji | w ciągu ~1 s `STM link disconnected -> connected`, potem `SET_FEED_TIMES ... ACK` i `TIME_SYNC ... ACK` |
| 2 | `status` | `state WAITING`, zegar STM = zegar Pi (±1 s), `sync ok` |
| 3 | `link` po 10 min | `CRC errors 0`, `STATUS lost` 0 lub bliskie 0 |
| 4 | `cmd spin` | silnik robi jedną porcję; w logu `feeding started (manual)`, potem `feeding finished after N s` |
| 5 | `config rev 0.5`, potem `cmd spin` | w logu `SET_REVOLUTION 0.50 ... ACK`; porcja o połowę krótsza |
| 6 | szybko 4 × `cmd spin` | **[odeślij]** która z kolei dostaje `NACK ... BUSY`: 4. (limit 3 obejmuje porcję w trakcie) czy 5. |
| 7 | `cmd stop` w trakcie porcji | silnik staje, kolejka pusta |
| 8 | reset STM przyciskiem NRST | w logu ostrzeżenie o resecie, w ciągu ~2 s konfiguracja i czas wysłane ponownie, `status` → `sync ok` |
| 9 | odłącz przewód Pi TX → STM RX (pin 8 ↔ PA10) na ≥ 6 s, potem podłącz | STM przestaje słyszeć heartbeat: w logu `STM reports NO_HB`, `status` pokazuje NO_HB; po podłączeniu `STM hears the Raspberry Pi again` |
| 10 | Ctrl+C i od razu start, potem `cmd spin` | porcja wykonana (losowy SEQ na starcie działa) |
| 11 | `config times HH:MM ...` z jedną godziną 2–3 min do przodu | karmienie odbywa się **raz**, w logu `feeding started (schedule)` |
| 12 | odłącz przewód STM TX → Pi RX (PA9 ↔ pin 10) na 10 s, potem podłącz | stan łącza `stale` → `disconnected` → `connected`, bez restartu aplikacji |

## 7. Lista kontrolna: kamera

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 13 | `camera` | `running`, model sensora, `fps` ~15, `frames` rośnie, `errors 0` |
| 14 | `/snapshot.jpg` w przeglądarce | ostre zdjęcie 1920×1080, **naturalne kolory** (niebieskawa skóra = zamienione R i B) **[odeślij]** zdjęcie albo opis |
| 15 | `/stream.mjpg` w przeglądarce | płynny podgląd ~10 kl./s; `camera` pokazuje `viewers 1`, po zamknięciu karty `0` |
| 16 | ostrość | domyślnie ciągły AF; jeśli „pływa”, w `[camera]` ustaw `focus = "2.5"` (dioptrie; ~2.5 to ok. 40 cm) i porównaj |
| 17 | obciążenie, przy otwartym podglądzie i bez niego | `top` (CPU procesu python), `vcgencmd measure_temp`, `vcgencmd get_throttled` (ma być `0x0`) **[odeślij]** |

## 8. Instalacja jako usługa i Tailscale

Po testach ręcznych (zatrzymaj ręcznie uruchomioną aplikację, bo port może mieć tylko jeden program):

```bash
cd ~/feeder-raspi
sudo ./deploy/install.sh          # ponownie po każdym git pull
journalctl -u feeder -f           # logi usługi
```

Usługa słucha na `127.0.0.1:8080` (konfiguracja w `/etc/feeder/feeder.toml`, dane w `/var/lib/feeder`).
Dostęp z zewnątrz tylko przez Tailscale:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo tailscale serve --bg 8080
tailscale serve status            # adres https://<nazwa-raspi>.<tailnet>.ts.net
```

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 18 | `sudo reboot` | po starcie usługa działa sama (`systemctl status feeder`), STM dostaje konfigurację |
| 19 | strona z telefonu przez Tailscale (Wi-Fi wyłączone, sieć komórkowa) | pełny interfejs po HTTPS; podgląd kamery działa |
| 20 | `cmd spin` z telefonu, potem `log` | wpis z Twoim loginem Tailscale: `(by ...@...)` |
| 21 | `sudo systemctl kill -s SIGKILL feeder` | systemd uruchamia usługę ponownie w ciągu kilku sekund |

## 9. Co odesłać

- wynik `ls -l /dev/ttyAMA0 /dev/serial*` (punkt 2) i `--check` (punkt 5),
- odpowiedź na punkt 6 (limit kolejki),
- wyjście komend `link` i `camera` po kilku minutach pracy,
- wszystkie linie `WARNING` / `ERROR` z logu,
- punkt 14 (kolory) i 17 (CPU, temperatura),
- wszystko, co zachowało się inaczej niż w tabelach.
