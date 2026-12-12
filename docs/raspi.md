# Karmnik: jak sterować STM32 z Raspberry Pi

Dokument dla osoby, która pisze program po stronie Raspi. Opisuje, co robi firmware STM,
jak go podłączyć, jakie komendy wysyłać, w jakim formacie i czego się spodziewać w odpowiedzi.

Formalna specyfikacja ramek jest w [protocol.md](protocol.md). Ten plik jest z nią zgodny
i dodaje to, czego specyfikacja nie mówi: zachowanie firmware i pułapki.

---

## 1. Podział ról

| | Raspi | STM32 (Blackpill F401) |
|---|---|---|
| Rola | master | slave |
| Odpowiada za | aktualny czas, konfigurację (godziny karmienia, wielkość porcji), decyzje i UI | silnik krokowy, 4 czujniki odbiciowe, harmonogram karmienia na własnym zegarze |
| Przy utracie łączności | ponawia komendy, zgłasza błąd | **dalej karmi** według ostatniego harmonogramu |

STM **nie zapisuje konfiguracji w pamięci trwałej**. Po resecie lub braku zasilania
nie zna godziny ani harmonogramu i nie karmi, dopóki Raspi nie wyśle ich ponownie (punkt 6).

---

## 2. Podłączenie

| STM32 | Raspi (złącze 40-pin) |
|---|---|
| PA9 (TX) | GPIO15 / RXD (pin 10) |
| PA10 (RX) | GPIO14 / TXD (pin 8) |
| GND | GND (np. pin 6) |

- Oba układy pracują na 3,3 V, więc konwerter poziomów nie jest potrzebny.
- Port: **57600 bps, 8N1**, bez kontroli przepływu.
- Po stronie Raspi:
  - W `raspi-config` włącz sprzętowy port szeregowy, ale **wyłącz konsolę logowania na porcie szeregowym**. Konsola wysyłałaby na linię śmieci.
  - Na Pi 3, 4 i Zero W domyślnie na tych pinach jest mini-UART. Pewniejszy jest pełny UART: dodaj `dtoverlay=disable-bt` w `config.txt`.
  - Port w systemie: `/dev/serial0`.
- Złącze USB płytki służy tylko do wgrywania firmware i debugowania (USB CDC). **Protokół działa wyłącznie po UART.**

---

## 3. Ramka

```
| SOF  | TYPE | SEQ | LEN | PAYLOAD      | CRC16       |
| 0xAA | u8   | u8  | u8  | LEN B (≤ 32) | u16, LE     |
```

- Wszystkie liczby są **little-endian**. `float` to 4 bajty IEEE-754.
- **CRC-16/CCITT-FALSE** (poly `0x1021`, init `0xFFFF`), liczone od `TYPE` do końca `PAYLOAD`, bez SOF.
  W Pythonie: `binascii.crc_hqx(data, 0xFFFF)`. Test: `b"123456789"` daje `0x29B1`.
- Przerwa między bajtami jednej ramki **nie może przekroczyć 50 ms**, inaczej STM ją odrzuci.
  Wysyłaj całą ramkę jednym `write()`.

---

## 4. Komendy Raspi → STM

| Komenda | TYPE | Payload | `struct` | Zakres wartości | ACK oznacza |
|---|---|---|---|---|---|
| `HEARTBEAT` | 0 | brak | — | — | (brak odpowiedzi) |
| `TIME_SYNC` | 4 | godz., min., sek. | `<3B` | 0–23, 0–59, 0–59 | zegar STM ustawiony |
| `CMD_SPIN` | 10 | brak, kierunek albo kierunek + n | —, `<B` albo `<2B` | kierunek 0/1, n 0–10 | porcja dodana do kolejki |
| `CMD_SET_REVOLUTION` | 11 | liczba sekwencji na porcję | `<f` | liczba całkowita 1–10 | nowa wartość działa od następnej porcji |
| `CMD_SET_FEED_TIMES` | 12 | 3 × (godz., min., sek.) | `<9B` | każda godzina poprawna | harmonogram podmieniony w całości |
| `CMD_STOP` | 13 | brak | — | — | silnik zatrzymany, kolejka wyczyszczona |
| `CMD_UNJAM` | 14 | czas w sekundach | `<H` | 1–600 | odblokowywanie rozpoczęte |

Szczegóły:

- **`TIME_SYNC`:** wysyłaj czas **lokalny** (z uwzględnieniem zmiany czasu letniego). STM liczy dalej od tej wartości, z rozdzielczością 1 s.
- **`CMD_SPIN`:** to **dodatkowa** porcja, niezależna od harmonogramu.
  - Jeśli silnik już pracuje, porcja trafia do kolejki i rusza zaraz po bieżącej.
  - W kolejce mieszczą się 3 porcje; kolejny `CMD_SPIN` dostanie NACK 3.
  - Porcja do przodu to `revolution` **sekwencji**. Jedna sekwencja to ¼ obrotu wstecz (żeby karma się nie zakleszczała)
    i potem 1 pełny obrót do przodu. Wielkość ruchu nie zależy od `revolution`, od niego zależy tylko liczba sekwencji.
    Przykład: `revolution = 2` daje ¼ wstecz, 1 do przodu, ¼ wstecz, 1 do przodu.
  - Przy obecnej prędkości (10 obr./min) jedna sekwencja trwa około 7,5 s.
  - Kierunek: bez payloadu albo `0` oznacza podawanie karmy, `1` ruch wstecz (np. do odblokowania podajnika).
    Porcja wstecz to pełne obroty wstecz, bez cofania o ¼. Inna wartość kierunku daje NACK 2.
    Harmonogram zawsze kręci do przodu.
  - Liczba sekwencji: opcjonalny drugi bajt `n` (1–10) nadpisuje `revolution` tylko dla tej jednej porcji.
    Brak drugiego bajtu albo `n = 0` oznacza `revolution`. `n > 10` daje NACK 2.
    Żeby podać `n`, trzeba też wysłać kierunek.
  - Przez całą porcję `STATUS` pokazuje stan 1 (karmi).
- **`CMD_SET_FEED_TIMES`:** kolejność slotów to rano, południe, popołudnie.
  - Jeśli którakolwiek godzina jest błędna, odpowiedzią jest NACK 2 i **nic się nie zmienia**.
  - Slotu nie da się wyłączyć. Obejście: ustaw dwa sloty na tę samą minutę, wtedy karmienie odbędzie się raz.
- **`CMD_STOP`:** przerywa bieżącą porcję i odblokowywanie, usuwa porcje czekające w kolejce. Nie wyłącza harmonogramu.
- **`CMD_UNJAM`:** odblokowuje zakleszczone ziarno. Przez zadany czas silnik powtarza ⅓ obrotu wstecz i ⅔ obrotu do przodu.
  - Na przykład `CMD_UNJAM 60` kręci tak przez 60 s. Po upływie czasu kończy bieżący ruch i staje.
  - Jeśli trwa karmienie, bieżąca porcja zostaje **przerwana i nie zostanie dokończona**.
    Porcje z kolejki, `CMD_SPIN` i karmienie z harmonogramu wysłane w trakcie ruszą po odblokowaniu.
  - Każdy cykl przesuwa podajnik w sumie o ⅓ obrotu do przodu, więc **w trakcie odblokowywania wysypuje się trochę karmy**
    (przy 10 obr./min około 3,3 obrotu na minutę).
  - Kolejny `CMD_UNJAM` w trakcie odblokowywania liczy czas od nowa.
  - Przez cały czas `STATUS` pokazuje stan 4 (odblokowywanie).

## 5. Wiadomości STM → Raspi

| Wiadomość | TYPE | Payload | Kiedy |
|---|---|---|---|
| `STATUS` | 1 | 25 B, opis niżej | co 1 s, niezależnie od komend |
| `ACK` | 2 | brak | odpowiedź na komendę, SEQ = SEQ komendy |
| `NACK` | 3 | `u8` kod | odpowiedź na komendę, SEQ = SEQ komendy |

**Kody NACK:**

| Kod | Znaczenie | Co zrobić |
|---|---|---|
| 1 | zła wiadomość: nieznany typ lub zła długość payloadu | błąd w kodzie Raspi, nie ponawiaj |
| 2 | wartość poza zakresem | popraw wartość, nie ponawiaj tej samej |
| 3 | zajęty: kolejka karmień pełna | spróbuj później |

**`STATUS`** (`struct.unpack("<B3B9Bf4H", payload)`):

| Pole | Format | Uwagi |
|---|---|---|
| `logic_state` | `B` | 0 = czeka na karmienie, 1 = karmi, 2 = pusty zasobnik, 3 = brak heartbeatu, 4 = odblokowywanie |
| `time` | `3B` | zegar STM; `00:00:00`, dopóki nie przyszedł `TIME_SYNC` |
| `feed_times` | `9B` | 3 × (godz., min., sek.); same zera, dopóki nie przyszedł `CMD_SET_FEED_TIMES` |
| `revolution` | `f` | liczba sekwencji na porcję; domyślnie 1.0 |
| `sensors` | `4H` | **na razie surowy odczyt ADC 0–4095, nie milimetry.** Czujniki nie są jeszcze skalibrowane |

- Jeśli działa kilka warunków naraz, `logic_state` pokazuje najważniejszy: odblokowywanie, karmienie, brak heartbeatu, pusty zasobnik.
- Stan „pusty” (2) jest na razie wyłączony w firmware, dopóki czujniki nie zostaną skalibrowane.
- SEQ w `STATUS` to osobny licznik STM, zwiększany o 1 przy każdym wysłaniu. Luka w numeracji oznacza zgubioną ramkę. Powrót do 0 może oznaczać reset STM.

---

## 6. Jak ma działać program na Raspi

### Wysyłanie komend
1. **Jedna komenda naraz.** Wyślij ją i czekaj na ACK albo NACK z tym samym SEQ.
2. **Brak odpowiedzi w ciągu 200 ms:** wyślij **identyczną** ramkę z **tym samym SEQ**. Łącznie najwyżej **3 wysłania** (pierwsze + 2 ponowienia), czyli około 600 ms. Potem zgłoś błąd łączności.
3. **Każda nowa komenda dostaje SEQ + 1** (po 255 wraca do 0). Na starcie programu wybierz **losowy** SEQ (wyjaśnienie w punkcie 7).
4. Ramki `STATUS` przychodzą w dowolnym momencie, także między komendą a jej ACK. Czytaj port w osobnym wątku i rozdzielaj ramki według `TYPE`.
5. **Nie odpowiadaj na `STATUS`.** Jeśli Raspi wyśle `ACK` albo `STATUS`, STM odpowie NACK 1.

### Cykliczne zadania
| Co | Jak często |
|---|---|
| `HEARTBEAT` (SEQ dowolny, np. 0) | co 1 s. Po 5 s bez żadnej ramki od Raspi STM przechodzi w stan 3 |
| `TIME_SYNC` | przy starcie i co godzinę |

### Uzgadnianie konfiguracji przy każdym `STATUS`
STM może się zresetować w dowolnej chwili i stracić konfigurację. Zamiast to wykrywać,
**porównuj każdy `STATUS` z konfiguracją, którą STM powinien mieć**:
- `feed_times` różne od Twoich: wyślij `CMD_SET_FEED_TIMES`;
- `revolution` różne o więcej niż 0.001: wyślij `CMD_SET_REVOLUTION`;
- `time` różni się od czasu Raspi o więcej niż 2 s: wyślij `TIME_SYNC`.

Ta sama reguła obsługuje start Raspi, start STM i reset STM, bez osobnej sekwencji startowej.

---

## 7. Pułapki

- **Ponowienie komendy z nowym SEQ wykona ją dwa razy.** Dla `CMD_SPIN` to podwójna porcja karmy.
  Przy ponowieniu wysyłaj zawsze tę samą ramkę.
- **Restart Raspi i powtórzenie SEQ.** STM pamięta ostatnią komendę (SEQ i typ) przez 5 s ciszy.
  Jeśli Raspi zrestartuje się szybciej i zacznie od tego samego SEQ, pierwsza komenda tego samego typu
  zostanie uznana za powtórkę i **nie zostanie wykonana** (STM odeśle tylko poprzednią odpowiedź).
  Dlatego SEQ na starcie ma być losowy.
- **Harmonogram działa z dokładnością do minuty.** Sekundy w `feed_times` są ignorowane.
  Slot odpala raz, gdy zegar STM wejdzie w daną minutę.
  - Jeśli ustawisz slot na bieżącą minutę, karmienie może się nie odbyć. Ustawiaj co najmniej minutę do przodu.
  - Jeśli `TIME_SYNC` przesunie zegar do przodu ponad godzinę karmienia, to karmienie przepadnie.
  - Jeśli `TIME_SYNC` cofnie zegar przed godzinę karmienia, która już minęła, karmienie może się powtórzyć.
    **Nie wysyłaj `TIME_SYNC` w minucie przed godziną karmienia ani w minucie po niej.**
- **Brak karmienia po resecie STM.** Harmonogram działa dopiero wtedy, gdy STM dostał **zarówno** `TIME_SYNC`, jak i `CMD_SET_FEED_TIMES`.
- **Port wymaga wyłącznego dostępu.** Nie może go trzymać jednocześnie konsola systemowa ani drugi program.

---

## 8. Kod referencyjny (Python)

Przetestowany na przykładowych ramkach z [protocol.md](protocol.md).

```python
import binascii
import struct

SOF = 0xAA
HEARTBEAT, STATUS, ACK, NACK, TIME_SYNC = 0, 1, 2, 3, 4
CMD_SPIN, CMD_SET_REVOLUTION, CMD_SET_FEED_TIMES, CMD_STOP, CMD_UNJAM = 10, 11, 12, 13, 14
STATUS_FORMAT = "<B3B9Bf4H"


def crc16(data: bytes) -> int:
    return binascii.crc_hqx(data, 0xFFFF)


def encode(msg_type: int, seq: int, payload: bytes = b"") -> bytes:
    body = bytes([msg_type, seq & 0xFF, len(payload)]) + payload
    return bytes([SOF]) + body + struct.pack("<H", crc16(body))


class Parser:
    def __init__(self):
        self.buf = bytearray()
        self.last = 0.0

    # returns a list of (type, seq, payload)
    def feed(self, data: bytes, now: float):
        if self.buf and now - self.last > 0.05:
            self.buf.clear()
        self.last = now
        frames = []
        for b in data:
            if not self.buf and b != SOF:
                continue
            self.buf.append(b)
            if len(self.buf) >= 4 and self.buf[3] > 32:
                self.buf.clear()
                continue
            if len(self.buf) >= 4 and len(self.buf) == 4 + self.buf[3] + 2:
                body = bytes(self.buf[1:-2])
                crc = struct.unpack("<H", self.buf[-2:])[0]
                if crc16(body) == crc:
                    frames.append((body[0], body[1], body[3:]))
                self.buf.clear()
        return frames
```

Budowanie payloadów:

```python
encode(TIME_SYNC, seq, struct.pack("<3B", now.hour, now.minute, now.second))
encode(CMD_SET_REVOLUTION, seq, struct.pack("<f", 2.0))
encode(CMD_SET_FEED_TIMES, seq, struct.pack("<9B", 8, 0, 0, 13, 0, 0, 18, 0, 0))
encode(CMD_SPIN, seq)
encode(CMD_SPIN, seq, struct.pack("<B", 1))  # reverse
encode(CMD_SPIN, seq, struct.pack("<2B", 0, 3))  # forward, 3 sequences
encode(CMD_STOP, seq)
encode(CMD_UNJAM, seq, struct.pack("<H", 60))
encode(HEARTBEAT, 0)
```

Odczyt odpowiedzi:

```python
# ACK:    (2, seq, b"")
# NACK:   (3, seq, bytes([kod]))
# STATUS: struct.unpack(STATUS_FORMAT, payload)
```

### Ramki do testów

| Opis | Bajty |
|---|---|
| `HEARTBEAT`, SEQ 1 | `AA 00 01 00 AD FF` |
| `TIME_SYNC` 12:34:56, SEQ 2 | `AA 04 02 03 0C 22 38 50 75` |
| `CMD_SET_REVOLUTION` 2.0, SEQ 3 | `AA 0B 03 04 00 00 00 40 C3 B5` |
| `ACK` dla SEQ 3 | `AA 02 03 00 AF F7` |
| `CMD_SPIN`, SEQ 4 | `AA 0A 04 00 99 C7` |
| `CMD_SPIN` wstecz, SEQ 5 | `AA 0A 05 01 01 8B 24` |
| `CMD_SPIN` do przodu, n = 3, SEQ 6 | `AA 0A 06 02 00 03 38 2E` |
| `CMD_SET_FEED_TIMES` 08:00, 13:00, 18:00, SEQ 5 | `AA 0C 05 09 08 00 00 0D 00 00 12 00 00 3A 74` |
| `CMD_STOP`, SEQ 6 | `AA 0D 06 00 6B 24` |
| `CMD_UNJAM` 60 s, SEQ 8 | `AA 0E 08 02 3C 00 FF 75` |
| `NACK` 2 dla SEQ 7 | `AA 03 07 01 02 FF 89` |

---

## 9. Repozytorium firmware w skrócie

| Ścieżka | Zawartość |
|---|---|
| `src/main.cpp` | pętla główna: odbiór komend, silnik, czujniki, harmonogram, `STATUS` co 1 s |
| `src/params.h` | piny i stałe (prędkość silnika, limity, timeouty) |
| `src/types.h` | typy wspólne: `Command`, `StatusPayload`, `LogicState`, `Result` |
| `src/communication/` | ramka, CRC, parser, kodowanie payloadów, ACK/NACK, wykrywanie powtórek |
| `src/feeder/` | logika: walidacja komend, kolejka porcji, harmonogram, wyliczanie stanu |
| `src/drivers/` | silnik krokowy (nieblokujący) i czujniki |
| `src/clock/` | zegar ustawiany przez `TIME_SYNC` |
| `docs/protocol.md` | specyfikacja protokołu |

**Budowanie i wgrywanie:** PlatformIO (`pio run -t upload`). Wgrywanie idzie przez DFU:
przytrzymaj BOOT0, naciśnij NRST, puść BOOT0.
