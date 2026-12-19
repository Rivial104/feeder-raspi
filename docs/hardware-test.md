# Test na sprzęcie: Raspberry Pi 5 + STM32 + kamera CSI

Instrukcja uruchomienia i sprawdzenia aplikacji na prawdziwym sprzęcie. Zakłada, że repozytorium
jest w `~/repos/feeder-raspi`, a aplikacja jest zainstalowana jako usługa systemd `feeder`
(punkt 3). Punkty 1–3 robi się raz.

Wyniki, które warto mi odesłać, są oznaczone **[odeślij]**.

**Ważne:** port szeregowy i kamerę może mieć otwarte tylko jeden program naraz. Gdy usługa
działa, `rpicam-still`, `--check` i ręczne uruchomienie aplikacji dostaną „busy” / „in use by
another process”. Przed nimi: `sudo systemctl stop feeder`, po nich: `sudo systemctl start feeder`.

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
# konsola logowania NIE może być na UART (zmienia /boot/firmware/cmdline.txt)
sudo raspi-config nonint do_serial_cons 1

# UART0 na GPIO14/15; "[all]" gwarantuje, że linia nie trafi pod filtr typu [cm5]
printf '\n[all]\ndtparam=uart0=on\n' | sudo tee -a /boot/firmware/config.txt

sudo timedatectl set-timezone Europe/Warsaw
sudo reboot
```

Po restarcie:

```bash
ls -l /dev/ttyAMA0 /dev/serial*     # /dev/ttyAMA0 musi istnieć
groups                              # Twój użytkownik: "dialout" i "video"
timedatectl                         # "System clock synchronized: yes"
rpicam-hello --list-cameras         # kamera wykryta (działa także przy uruchomionej usłudze)
```

Na Pi 5 `/dev/serial0 -> ttyAMA10` to normalne: `serial0` wskazuje osobne złącze debug, a STM jest
na `/dev/ttyAMA0` (GPIO14/15). Dlatego aplikacja używa wprost `/dev/ttyAMA0`.

Zdjęcie testowe narzędziami systemowymi (kamerę trzyma usługa, więc najpierw ją zatrzymaj):

```bash
sudo systemctl stop feeder
rpicam-still -o ~/test.jpg
sudo systemctl start feeder
```

## 3. Instalacja i aktualizacja

```bash
git clone https://github.com/Rivial104/feeder-raspi.git ~/repos/feeder-raspi   # raz
cd ~/repos/feeder-raspi
sudo ./deploy/install.sh
```

Skrypt instaluje aplikację do `/opt/feeder/venv`, konfigurację do `/etc/feeder/feeder.toml`
(tylko jeśli jej nie ma), dane trzyma w `/var/lib/feeder` i uruchamia usługę `feeder`.
Na końcu wypisuje ostrzeżenia, np. o brakującym `dtparam=uart0=on`: popraw je i zrób restart.

Aktualizacja po zmianach w repozytorium:

```bash
cd ~/repos/feeder-raspi && git pull && sudo ./deploy/install.sh
```

Konfiguracja: `sudo nano /etc/feeder/feeder.toml`, potem `sudo systemctl restart feeder`.

## 4. Autodiagnostyka

```bash
sudo systemctl stop feeder
/opt/feeder/venv/bin/python -m feeder --check --config /etc/feeder/feeder.toml
sudo systemctl start feeder
```

Sprawdza konfigurację rozruchu, katalog danych, port, odbiór STATUS od STM, NTP, kamerę i usługę;
przy każdym błędzie podpowiada, co poprawić. Wszystko powinno być `OK`, a `service` jako `WARN`
(bo usługa była na chwilę zatrzymana). **[odeślij]** wynik, jeśli jest w nim `FAIL`.

## 5. Praca z aplikacją

### A. Usługa + strona (zwykły tryb)

Usługa słucha tylko na `127.0.0.1:8080`, więc z PC wchodzi się tunelem SSH (do czasu Tailscale):

```bash
# na PC
ssh -L 8080:localhost:8080 rivial@feeder
# w przeglądarce na PC: http://localhost:8080
```

Komendy z list kontrolnych wpisujesz w terminalu na dole strony (`help` pokazuje wszystkie).
Logi w drugim oknie SSH:

```bash
journalctl -u feeder -f
```

### B. Ręcznie, logi i terminal w jednym oknie (opcjonalnie)

Uruchamia dokładnie tę samą aplikację i konfigurację co usługa, jako użytkownik `feeder`:

```bash
sudo systemctl stop feeder
sudo -u feeder /opt/feeder/venv/bin/python -m feeder --config /etc/feeder/feeder.toml --repl
# Ctrl+C kończy; potem:
sudo systemctl start feeder
```

Strona działa w tym trybie tak samo (tunel SSH jak w A).

## 6. Lista kontrolna: STM

Komendy wpisujesz w terminalu na stronie (albo w trybie B). „Restart aplikacji” to
`sudo systemctl restart feeder` (strona sama połączy się ponownie).

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 1 | restart aplikacji, patrz w log | w ciągu ~1 s `STM link disconnected -> connected`, potem `TIME_SYNC ... ACK` (i `SET_FEED_TIMES ... ACK`, jeśli STM nie miał harmonogramu) |
| 2 | `status` | `state WAITING`, zegar STM = zegar Pi (±1 s), `sync ok` |
| 3 | `link` po 10 min | `CRC errors 0`, `STATUS lost` 0 lub bliskie 0 |
| 4 | `cmd spin` (albo przycisk FEED) | silnik robi jedną porcję; w logu `feeding started (manual)`, potem `feeding finished after N s` |
| 4b | `cmd spin -1` | silnik robi 1 pełny obrót **wstecz**; w logu `reverse spin: SPIN reverse n=1: ACK` i `feeding started (manual, reverse)`; przycisk FEED dalej kręci do przodu |
| 4c | `cmd spin 3` | porcja z 3 sekwencji (za każdym razem ¼ wstecz, 1 do przodu), niezależnie od `config rev`; w logu `SPIN n=3: ACK` |
| 5 | `config rev 2`, potem `cmd spin` | w logu `SET_REVOLUTION 2 ... ACK`; porcja z 2 sekwencji. `config rev 1.5` daje błąd (tylko liczby całkowite 1–10) |
| 6 | szybko 4 × `cmd spin` (strzałka ↑ + Enter), potem `cmd stop` | czwarty dostaje `NACK ... BUSY` (limit 3 porcji obejmuje porcję w trakcie; potwierdzone) |
| 7 | `cmd stop` w trakcie porcji | silnik staje, kolejka pusta |
| 7b | `cmd unjam 20` | silnik przez ~20 s kręci ⅓ obrotu wstecz, ⅔ do przodu; panel stanu pokazuje UNJAMMING; w logu `unjamming started`, potem `unjamming finished after 20 s` |
| 7c | `cmd spin`, w trakcie porcji `cmd unjam 10`, potem `cmd stop` przed końcem | w logu `feeding interrupted ...: portion not finished`; `cmd stop` od razu kończy odblokowywanie |
| 8 | reset STM przyciskiem NRST | w logu ostrzeżenie o resecie, w ciągu ~2 s konfiguracja i czas wysłane ponownie, `status` → `sync ok` |
| 9 | odłącz przewód Pi TX → STM RX (pin 8 ↔ PA10) na ≥ 6 s, potem podłącz | STM przestaje słyszeć heartbeat: w logu `STM reports NO_HB`, panel stanu pokazuje NO HEARTBEAT; po podłączeniu `STM hears the Raspberry Pi again` |
| 10 | restart aplikacji i zaraz potem `cmd spin` | porcja wykonana (losowy SEQ na starcie działa) |
| 11 | `config times HH:MM ...` z jedną godziną 2–3 min do przodu | karmienie odbywa się **raz**, w logu `feeding started (schedule)` |
| 12 | odłącz przewód STM TX → Pi RX (PA9 ↔ pin 10) na 10 s, potem podłącz | stan łącza `stale` → `disconnected` → `connected`, bez restartu aplikacji |

Po teście przywróć swoje ustawienia, np. `config times 08:00 13:00 18:00` i `config rev 1`.

## 7. Lista kontrolna: kamera

Kamera to ov5647 (Camera Module v1): stała ostrość ustawiana pokrętłem obiektywu, bez autofokusa.
Tryby sensora: 640×480, 1296×972 (pełne pole widzenia), 1920×1080 (wycięty środek matrycy, węższe
pole widzenia), 2592×1944. Domyślnie `main_size = [1920, 1080]`.

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 13 | `camera` | `running`, `ov5647`, `fps` ~15, `frames` rośnie, `errors 0` |
| 14 | Captures → zdjęcie → Download | ostre zdjęcie, **naturalne kolory** (niebieskawa skóra = zamienione R i B) **[odeślij]** zdjęcie albo opis |
| 15 | podgląd na stronie | płynny obraz ~10 kl./s; `camera` pokazuje `viewers 1`, po zamknięciu karty `0` |
| 16 | pole widzenia | jeśli obraz jest za bardzo „przybliżony”, w `/etc/feeder/feeder.toml` ustaw `[camera]` `main_size = [1296, 972]` i `lores_size = [640, 480]`, restart, porównaj |
| 17 | obciążenie, z otwartym podglądem i bez | `top` (CPU procesu python), `vcgencmd measure_temp`, `vcgencmd get_throttled` (ma być `0x0`) **[odeślij]** |

### Zdjęcia przy ruchu (etap 10.1)

Działają całą dobę (także w nocy; ograniczenie godzin: `active_hours`), zapisują się w
`/var/lib/feeder/captures` (limit 5 GB, najstarsze kasowane). Ustawienia: sekcja `[capture]`
w `/etc/feeder/feeder.toml` (opis w `config/feeder.example.toml`).

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 22 | pomachaj ręką przed kamerą | w logu `motion event N: k photo(s) in X s`; `captures` pokazuje nowe zdjęcia |
| 23 | przycisk **Captures** pod obrazem | galeria miniatur; kliknięcie otwiera zdjęcie w pełnej rozdzielczości (←/→, Download) |
| 24 | dzień pracy przy karmniku, potem `captures` | **[odeślij]** liczba zdjęć i zdarzeń, ile z nich to ptaki, a ile fałszywe alarmy (liście, cienie, światło) |

Za dużo fałszywych alarmów: zwiększ `min_area` (np. `0.01`); ptaki nie łapane: zmniejsz (np. `0.003`).
Wstrzymanie bez restartu: `captures pause` / `captures resume`.

### Detektor ptaków (etap 10.2)

Model eksportuje się raz, **na PC** (potrzebny Python 3 i ok. 1 GB miejsca na chwilę):

```bash
cd ~/repos/feeder/feeder-raspi        # repo na PC
tools/export_yolo.sh                  # na końcu wypisze polecenia scp/ssh; wykonaj je
```

Na Raspi: `cd ~/repos/feeder-raspi && git pull && sudo ./deploy/install.sh`, potem
`sudo systemctl restart feeder`.

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 25 | `captures` | linia `detector`: `ready`, model `onnx:yolo11n.onnx`, czas tagowania (ms) |
| 26 | stare zdjęcia | przy starcie tagowane w tle; w `captures` liczba `pending` spada do 0 |
| 27 | przycisk **Birds** pod obrazem | zdjęcia z ptakami, zielone ramki z pewnością („bird 87%”) |
| 28 | dzień pracy | **[odeślij]** `captures`: ile zdjęć z ptakami, ile bez niczego, czas tagowania; czy ramki trafiają w ptaki |
| 29 | ptak nie został otagowany: w galerii (All) odczytaj numer zdjęcia z adresu `/captures/<id>.jpg`, potem `captures detect <id>` | lista wszystkiego, co model widzi z pewnością ≥ 5% (np. `book 81%`, `bird 12%`) |
| 30 | przycisk **Stats** pod obrazem | liczby i dwa wykresy; linie godzin karmienia na wykresie doby |
| 31 | galeria → **Label birds**, wybierz gatunek | „saved ✓”, gatunek na ramce, przejście do następnego zdjęcia; `labels` w terminalu pokazuje licznik |
| 32 | galeria → **Export** (gdy są etykiety) | pobiera się `feeder-dataset-RRRRMMDD.zip` z wycinkami ptaków w katalogach gatunków |

## 8. Tailscale

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo tailscale serve --bg 8080
tailscale serve status            # adres https://<nazwa-raspi>.<tailnet>.ts.net
```

W panelu Tailscale wyłącz dla Raspi wygasanie klucza (Key expiry), inaczej po kilku miesiącach
urządzenie wypadnie z sieci.

| # | Co zrobić | Czego się spodziewać |
|---|---|---|
| 18 | `sudo reboot` | po starcie usługa działa sama (`systemctl status feeder`), STM dostaje konfigurację |
| 19 | strona z telefonu przez Tailscale (Wi-Fi wyłączone, sieć komórkowa) | pełny interfejs po HTTPS; podgląd kamery działa |
| 20 | `cmd spin` z telefonu, potem `log` | wpis z Twoim loginem Tailscale: `(by ...@...)` |
| 21 | `sudo systemctl kill -s SIGKILL feeder` | systemd uruchamia usługę ponownie w ciągu kilku sekund |

## 9. Gdy coś nie działa

| Objaw | Co sprawdzić |
|---|---|
| `--check`: `STM link` „no data” | przewody (PA9 → pin 10, GND), zasilanie i firmware STM; potem test pętli zwrotnej niżej |
| `--check`: „data received but no valid frame” | prędkość (57600), zamienione lub zaszumione linie, wspólna masa |
| „busy” / „in use by another process” | port lub kamerę trzyma usługa: `sudo systemctl stop feeder` |
| `cannot open /dev/ttyAMA0` w logu | brak `dtparam=uart0=on` albo konsola na UART (punkt 2) |
| strona nie odpowiada | `systemctl status feeder`, `journalctl -u feeder -e`; tunel SSH aktywny? |

Test pętli zwrotnej UART (bez STM): zatrzymaj usługę, odłącz STM, zewrzyj zworką pin 8 z pinem 10:

```bash
sudo systemctl stop feeder
/opt/feeder/venv/bin/python -c "import serial; s=serial.Serial('/dev/ttyAMA0', 57600, timeout=1); s.write(b'feeder'); print(s.read(6))"
```

Oczekiwane `b'feeder'`; `b''` oznacza zły port albo konsolę na UART. Potem zdejmij zworkę, podłącz
STM i `sudo systemctl start feeder`.

## 10. Co odesłać

- wynik `--check` (punkt 4), jeśli był w nim `FAIL`,
- wyjście komend `link` i `camera` po kilku minutach pracy,
- wszystkie linie `WARNING` / `ERROR` z `journalctl -u feeder`,
- punkt 14 (kolory) i 17 (CPU, temperatura),
- punkt 24 (zdjęcia: ptaki vs fałszywe alarmy) i 28 (detektor),
- wszystko, co zachowało się inaczej niż w tabelach.
