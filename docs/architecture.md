# Architektura aplikacji Raspi: karmnik automatyczny

Dokument opisuje projekt aplikacji działającej na Raspberry Pi, która:

- steruje STM32 po UART zgodnie z [protocol.md](protocol.md) i [raspi.md](raspi.md),
- obsługuje kamerę i udostępnia podgląd na żywo,
- hostuje stronę WWW z podglądem kamery, panelem statusu i terminalem komend,
- jest dostępna zdalnie przez Tailscale.

---

## 1. Założenia i decyzje

| Obszar | Decyzja | Dlaczego |
|---|---|---|
| Język | Python 3.11+ (Raspberry Pi OS Bookworm) | kod referencyjny protokołu jest w Pythonie, Picamera2 jest w Pythonie |
| Model współbieżności | jeden `asyncio` event loop + wątek czytający UART + wątek kamery | UART i kamera to blokujące API, reszta (WWW, logika) jest asynchroniczna |
| Serwer WWW | FastAPI + uvicorn | REST, WebSocket i streaming w jednym procesie, mało zależności |
| Sprzęt | Raspberry Pi 5 8 GB, kamera CSI, Ethernet do routera | |
| Kamera | Picamera2, kamera działa **bez przerwy**, dwa strumienie (`main` + `lores`) | z tych samych klatek korzystają podgląd i (później) analiza obrazu |
| Podgląd kamery | MJPEG po HTTP (`multipart/x-mixed-replace`) | zwykły `<img>` w przeglądarce, małe opóźnienie, działa przez Tailscale bez dodatkowych usług |
| Analiza obrazu (później) | osobny proces na Raspi, klatki przez pamięć współdzieloną; opcjonalnie RTSP do analizy na PC | inferencja nie blokuje sterowania karmnikiem; ten sam kod działa lokalnie i na PC |
| Czas | NTP z internetu (`systemd-timesyncd`), Raspi przekazuje go do STM przez `TIME_SYNC` | STM nie ma źródła czasu |
| Frontend | statyczny HTML + CSS + JS bez frameworka i bez kroku budowania | brak Node.js na Raspi, mała aplikacja, łatwy deploy |
| Terminal | własna konsola komend aplikacji (wzorzec Command), **nie** powłoka systemowa | wystawienie shella przez WWW byłoby furtką do całego systemu |
| Źródło prawdy o konfiguracji | Raspi (plik JSON na dysku) | STM nie zapisuje konfiguracji, po resecie trzeba ją odtworzyć |
| Dostęp zdalny | aplikacja słucha na `127.0.0.1`, na zewnątrz wystawia ją `tailscale serve` (HTTPS) | strona widoczna tylko w tailnecie, certyfikat TLS za darmo, tożsamość użytkownika w nagłówku |
| Tryb deweloperski | symulator STM + sztuczna kamera | pełna praca i testy na PC/WSL bez sprzętu |

---

## 2. Widok ogólny

```mermaid
flowchart LR
    subgraph Browser["Przeglądarka (przez Tailscale)"]
        UI["index.html<br/>kamera / status / terminal"]
    end

    subgraph Pi["Raspberry Pi: proces feeder"]
        direction TB
        WEB["web<br/>FastAPI: REST, WebSocket, MJPEG"]
        CON["console<br/>Console + komendy"]
        SVC["domain<br/>FeederService"]
        REC["domain<br/>Reconciler"]
        CFG["domain<br/>ConfigStore"]
        ST["domain<br/>FeederState"]
        LINK["link<br/>StmLink"]
        PROTO["protocol<br/>Frame, FrameParser, komunikaty"]
        TR["link<br/>SerialTransport / SimTransport"]
        CAM["camera<br/>Picamera2Camera + FrameHub"]
        VIS["vision (później)<br/>proces analizy obrazu"]
        BUS["core<br/>EventBus + EventLog"]
    end

    STM["STM32<br/>(UART 57600 8N1)"]
    CAMHW["Kamera CSI"]

    UI <-- "HTTPS (tailscale serve)" --> WEB
    WEB --> CON --> SVC
    WEB --> SVC
    WEB --> CAM
    SVC --> LINK
    SVC --> CFG
    REC --> LINK
    REC --> CFG
    LINK --> PROTO
    LINK --> TR <--> STM
    CAM <--> CAMHW
    CAM -- "klatki (shared memory)" --> VIS
    VIS -. "wizyty ptaków" .-> BUS
    LINK -. "STATUS, zdarzenia łącza" .-> BUS
    REC -. zdarzenia .-> BUS
    BUS -. "STATUS" .-> REC
    BUS -. "STATUS" .-> ST
    BUS -. "push" .-> WEB
```

Warstwy, od dołu:

1. **protocol**: czyste funkcje i klasy bez I/O: ramka, CRC, parser, typowane komunikaty. W pełni testowalne jednostkowo.
2. **link**: transport bajtów (UART albo symulator) i `StmLink`, który realizuje zasady protokołu: SEQ, ACK/NACK, ponowienia, heartbeat, rozdzielanie ramek.
3. **domain**: logika karmnika: pożądana konfiguracja, uzgadnianie jej ze stanem STM, operacje użytkownika, bieżący stan.
4. **console**: tekstowy interfejs do `FeederService` (to, co widzi terminal na stronie).
5. **camera**: ciągłe przechwytywanie klatek i rozsyłanie ich do odbiorców (podgląd WWW, później analiza).
6. **vision** (później): wykrywanie i rozpoznawanie ptaków, statystyki wizyt; osobny proces.
7. **web**: HTTP/WebSocket, cienka warstwa nad `FeederService`, `Console` i `MjpegPreview`.
8. **core**: magistrala zdarzeń, dziennik zdarzeń, ustawienia, `Application` (kompozycja i cykl życia).

Zależności idą tylko w dół. `web` nie zna `StmLink`, `domain` nie zna FastAPI.

---

## 3. Struktura repozytorium

```
feeder-raspi/
├── pyproject.toml
├── config/
│   └── feeder.example.toml          # ustawienia: port, kamera, host, ścieżki
├── src/feeder/
│   ├── __main__.py                  # python -m feeder [--sim] [--config ...]
│   ├── app.py                       # Application: składa obiekty, start/stop
│   ├── settings.py                  # Settings (dataclass) ładowane z TOML
│   ├── core/
│   │   ├── events.py                # EventBus (pub/sub na asyncio)
│   │   └── eventlog.py              # EventLog (bufor cykliczny) + handler logging
│   ├── protocol/
│   │   ├── frame.py                 # MsgType, Frame, crc16, encode
│   │   ├── parser.py                # FrameParser (automat stanów, timeout 50 ms)
│   │   └── messages.py              # Command i podklasy, StatusMessage, NackCode
│   ├── link/
│   │   ├── transport.py             # Transport (ABC)
│   │   ├── serial_transport.py      # SerialTransport (pyserial + wątek)
│   │   ├── sim_transport.py         # SimTransport (w pamięci, do StmSimulator)
│   │   └── stm_link.py              # StmLink, CommandResult, LinkStats, LinkState
│   ├── sim/
│   │   └── stm_simulator.py         # StmSimulator: zachowanie firmware w Pythonie
│   ├── domain/
│   │   ├── config_store.py          # FeederConfig, ConfigStore (JSON, zapis atomowy)
│   │   ├── reconciler.py            # Reconciler: STATUS vs konfiguracja
│   │   ├── state.py                 # FeederState: ostatni STATUS, łącze, historia
│   │   ├── clock.py                 # SystemClock: czas lokalny, czy NTP zsynchronizowany
│   │   └── service.py               # FeederService: fasada operacji
│   ├── console/
│   │   ├── console.py               # Console: parsowanie linii, dispatch
│   │   ├── base.py                  # ConsoleCommand (ABC), ConsoleOutput
│   │   └── commands/                # help, status, cmd, config, link, log, camera
│   ├── camera/
│   │   ├── base.py                  # Camera (ABC), CameraFrame, FrameSink (ABC)
│   │   ├── picamera2_camera.py      # dwa strumienie: main + lores
│   │   ├── fake_camera.py           # obraz testowy z zegarem (tryb --sim)
│   │   ├── hub.py                   # FrameHub: rozsyła klatki do odbiorców
│   │   ├── preview.py               # MjpegPreview: JPEG dla przeglądarki
│   │   └── shm_sink.py              # SharedMemorySink: klatki dla procesu vision (później)
│   ├── vision/                      # (później) analiza obrazu, patrz §12
│   │   ├── worker.py                # proces: odbiór klatek, pipeline, wyniki
│   │   ├── pipeline.py              # MotionGate → Detector → VisitTracker → SpeciesClassifier
│   │   ├── detector.py, classifier.py, tracker.py
│   │   └── store.py                 # VisitStore (SQLite): wizyty ptaków, statystyki
│   └── web/
│       ├── server.py                # create_app(), lifespan
│       ├── api.py                   # REST
│       ├── stream.py                # /stream.mjpg
│       ├── ws.py                    # WebSocketHub
│       └── static/
│           ├── index.html
│           ├── app.css
│           └── js/ (main.js, ws.js, camera.js, status.js, terminal.js)
├── tests/
│   ├── protocol/  link/  domain/  console/  web/
│   └── conftest.py                  # fixture: symulator + link + serwis
├── deploy/
│   ├── feeder.service               # unit systemd
│   └── install.sh
└── docs/
```

Podpakiet nazywa się `domain`, a nie `feeder`, żeby uniknąć importów `feeder.feeder`.

---

## 4. Moduły i klasy

### 4.1 `protocol`: ramki i komunikaty (bez I/O)

```mermaid
classDiagram
    class MsgType {
        <<IntEnum>>
        HEARTBEAT=0
        STATUS=1
        ACK=2
        NACK=3
        TIME_SYNC=4
        CMD_SPIN=10
        CMD_SET_REVOLUTION=11
        CMD_SET_FEED_TIMES=12
        CMD_STOP=13
        CMD_UNJAM=14
    }
    class Frame {
        <<dataclass frozen>>
        +type: int
        +seq: int
        +payload: bytes
        +encode() bytes
    }
    class FrameParser {
        +stats: ParserStats
        +feed(data: bytes, now: float) list~Frame~
    }
    class Command {
        <<abstract>>
        +msg_type: MsgType
        +payload() bytes
        +validate()
        +idempotent: bool
    }
    class TimeSync { +time: time }
    class Spin { +direction: SpinDirection }
    class SetRevolution { +revolutions: float }
    class SetFeedTimes { +times: tuple~time~ }
    class Stop
    class Unjam { +seconds: int }
    class StatusMessage {
        <<dataclass frozen>>
        +seq: int
        +logic_state: LogicState
        +time: time
        +feed_times: tuple
        +revolution: float
        +sensors_mm: tuple~int~
        +from_frame(frame)$ StatusMessage
    }
    class NackCode {
        <<IntEnum>>
        BAD_MESSAGE=1
        BAD_VALUE=2
        BUSY=3
    }
    Command <|-- TimeSync
    Command <|-- Spin
    Command <|-- SetRevolution
    Command <|-- SetFeedTimes
    Command <|-- Stop
    Command <|-- Unjam
```

- `crc16(data) = binascii.crc_hqx(data, 0xFFFF)`, `Frame.encode()` składa `AA TYPE SEQ LEN PAYLOAD CRC`.
- `FrameParser` to kod referencyjny z [raspi.md](raspi.md) §8 opakowany w klasę, z licznikami: `crc_errors`, `oversize`, `timeouts`.
- `Command.validate()` sprawdza zakresy **przed** wysłaniem (`0 < rev ≤ 10`, poprawne godziny), żeby błędy użytkownika nie kończyły się NACK 2.
- Komendy są niemutowalne (`frozen dataclass`), więc ponowienie wysyła dokładnie te same bajty.

### 4.2 `link`: komunikacja z STM

```mermaid
classDiagram
    class Transport {
        <<abstract>>
        +open(on_bytes: Callable)
        +close()
        +write(data: bytes)
    }
    class SerialTransport {
        -serial: serial.Serial
        -reader_thread: Thread
    }
    class SimTransport {
        -simulator: StmSimulator
    }
    class StmLink {
        +state: LinkState
        +stats: LinkStats
        +start()
        +stop()
        +send(cmd: Command) CommandResult
        -_on_frame(frame)
        -_heartbeat_loop()
        -_watchdog_loop()
    }
    class CommandResult {
        <<dataclass>>
        +outcome: Outcome
        +nack_code: NackCode?
        +attempts: int
        +seq: int
    }
    class LinkState {
        <<Enum>>
        CONNECTED
        STALE
        DISCONNECTED
    }
    Transport <|-- SerialTransport
    Transport <|-- SimTransport
    StmLink o-- Transport
    StmLink *-- FrameParser
    StmLink ..> CommandResult
    StmLink ..> EventBus : publikuje StatusMessage, LinkState
```

Zachowanie `StmLink`:

| Zasada z dokumentacji | Realizacja |
|---|---|
| jedna komenda naraz | `asyncio.Lock` wokół `send()`; reconciler i użytkownik czekają w kolejce FIFO |
| SEQ losowy na starcie, potem +1 mod 256 | `self._seq = random.randrange(256)` w konstruktorze |
| 200 ms na odpowiedź, ponowienie tymi samymi bajtami | `asyncio.wait_for(future, 0.2)`; ta sama zakodowana ramka wysyłana ponownie |
| najwyżej 3 wysłania (pierwsze + 2 ponowienia) | `max_attempts = 3`; po trzecim wysłaniu bez odpowiedzi wynik `TIMEOUT`, czyli najpóźniej po ok. 600 ms |
| ACK/NACK rozpoznawany po SEQ | jeden oczekujący `Future` dla bieżącego SEQ; ACK z innym SEQ (spóźniona odpowiedź) jest liczony i ignorowany |
| STATUS w dowolnym momencie | wątek UART przekazuje bajty do pętli przez `loop.call_soon_threadsafe`, parser działa w pętli, STATUS trafia do `EventBus` |
| HEARTBEAT co 1 s | osobne zadanie `asyncio`, SEQ = 0, poza blokadą komend (nie czeka na odpowiedź) |
| cała ramka jednym `write()` | `Transport.write()` przyjmuje gotową ramkę; zapis chroniony blokadą, żeby ramki się nie przeplatały |

Dodatkowo `StmLink` prowadzi `LinkStats`: odebrane ramki, błędy CRC, zgubione STATUS (luki w SEQ statusu), ponowienia, timeouty, wiek ostatniej ramki. Watchdog ustawia `LinkState`:
`CONNECTED` (STATUS młodszy niż 2,5 s), `STALE` (do 5 s), `DISCONNECTED` (dłużej). Zmiana stanu to zdarzenie na magistrali.

**Wynik `TIMEOUT` nie znaczy „nie wykonano”.** Mogła zginąć tylko odpowiedź. Dla `CMD_SPIN` UI pokazuje „brak potwierdzenia, sprawdź status”, a aplikacja **nigdy** nie ponawia go automatycznie z nowym SEQ (podwójna porcja, [raspi.md](raspi.md) §7).

`SerialTransport` przy `SerialException` zamyka port, zgłasza zdarzenie i próbuje otworzyć go ponownie co kilka sekund.

### 4.3 `sim`: symulator STM

`StmSimulator` odtwarza zachowanie firmware: STATUS co 1 s z własnym licznikiem SEQ, ACK/NACK, pamięć ostatniej komendy (SEQ + typ) z zapominaniem po 5 s ciszy, kolejka 3 porcji, `NO_HB` po 5 s bez ramek, porcja do przodu trwająca `sekwencje × 1,25 obrotu × 6 s` (10 obr./min; sekwencja = ¼ obrotu wstecz + 1 obrót do przodu), porcja wstecz `n × 6 s`, `CMD_SPIN` z 0–2 B payloadu (kierunek 0/1, `n` 0–10; inaczej NACK 2), `CMD_SET_REVOLUTION` tylko liczba całkowita 1–10, `CMD_UNJAM` 1–600 s (stan `UNJAMMING`, przerywa bieżącą porcję, kolejka rusza po nim, `CMD_STOP` go kończy), zegar od `00:00:00` do pierwszego `TIME_SYNC`.
Ma też „zakłócenia” sterowane z testów: gubienie N-tej odpowiedzi, psucie CRC, reset (utrata konfiguracji).

Uruchamiany na dwa sposoby:
- w procesie, przez `SimTransport` (`python -m feeder --sim`, testy),
- jako osobny proces na pseudoterminalu (`python -m feeder.sim --pty`, wypisuje `/dev/pts/N`), żeby przetestować prawdziwy `SerialTransport` bez sprzętu.

### 4.4 `domain`: logika karmnika

```mermaid
classDiagram
    class FeederConfig {
        <<dataclass frozen>>
        +feed_times: tuple~time~
        +revolution: float
        +validate()
    }
    class ConfigStore {
        +current: FeederConfig
        +load()
        +update(cfg: FeederConfig)
    }
    class Reconciler {
        +on_status(status: StatusMessage)
        -_needs_feed_times(status) bool
        -_needs_revolution(status) bool
        -_needs_time_sync(status) bool
        -_in_feed_guard_window(now) bool
    }
    class FeederState {
        +last_status: StatusMessage?
        +link_state: LinkState
        +in_sync: bool
        +snapshot() dict
    }
    class SystemClock {
        +now() datetime
        +is_ntp_synchronized() bool
    }
    class FeederService {
        +spin(actor) CommandResult
        +stop(actor) CommandResult
        +set_revolution(x, actor)
        +set_feed_times(times, actor)
        +sync_time(actor) CommandResult
        +state() dict
    }
    FeederService --> StmLink
    FeederService --> ConfigStore
    FeederService --> FeederState
    Reconciler --> StmLink
    Reconciler --> ConfigStore
    Reconciler --> SystemClock
```

**`ConfigStore`** trzyma pożądaną konfigurację (godziny karmienia, liczba sekwencji na porcję, pole `revolution`: liczba całkowita 1–10) w `/var/lib/feeder/config.json`. Zapis jest atomowy (plik tymczasowy, `fsync`, `rename`), więc odcięcie zasilania nie zostawi uszkodzonego pliku. Zmiana konfiguracji to zdarzenie na magistrali.

**`Reconciler`** realizuje zasadę z [raspi.md](raspi.md) §6: przy każdym STATUS porównuje stan STM z pożądanym.

| Pole | Warunek wysłania | Komenda |
|---|---|---|
| `feed_times` | 9 bajtów różnych od konfiguracji | `CMD_SET_FEED_TIMES` |
| `revolution` | `abs(różnica) > 0.001` | `CMD_SET_REVOLUTION` |
| `time` | różnica z czasem lokalnym > 2 s (liczona modulo 24 h) albo minęła godzina od ostatniej synchronizacji | `TIME_SYNC` |

Zabezpieczenia w reconcilerze:
- **Nie wysyła `TIME_SYNC`, dopóki zegar Raspi nie jest zsynchronizowany przez NTP.** Raspi (poza Pi 5) nie ma zegara RTC; po starcie bez sieci miałoby zły czas i przestawiłoby STM. Sprawdzenie: plik `/run/systemd/timesync/synchronized` albo `timedatectl show -p NTPSynchronized`. UI pokazuje ostrzeżenie.
- **Okno ochronne wokół godzin karmienia:** `TIME_SYNC` jest wstrzymywany od minuty przed do minuty po każdej godzinie karmienia ([raspi.md](raspi.md) §7).
- **Okres karencji po ACK (ok. 2,5 s):** STATUS wysłany przed zastosowaniem komendy nie wywoła jej ponownie.
- **Jedno uzgadnianie naraz** i odstęp po błędzie (np. 5 s), żeby nie zalewać łącza przy rozłączonym STM.
- NACK 1 lub 2 na komendę konfiguracyjną to błąd po stronie Raspi: zdarzenie `ERROR`, bez ponawiania w kółko.

Ta sama reguła obsługuje start Raspi, start STM i reset STM; nie ma osobnej sekwencji startowej.

**`FeederState`** subskrybuje STATUS i zdarzenia łącza, trzyma ostatni stan i wykrywa przejścia (np. `WAITING → FEEDING` daje zdarzenie „karmienie rozpoczęte”, z informacją, czy było ręczne czy z harmonogramu). `snapshot()` zwraca słownik gotowy do JSON-a dla UI.

**`FeederService`** to fasada: jedyne miejsce, przez które UI (REST, konsola) zmienia cokolwiek. Każda operacja przyjmuje `actor` (np. login z Tailscale), zapisywany w dzienniku zdarzeń.

### 4.5 `core`: zdarzenia i cykl życia

- **`EventBus`**: prosty pub/sub na `asyncio`. Tematy: `status`, `link`, `config`, `event`. Każdy subskrybent ma własną ograniczoną kolejkę; wolny klient WebSocket gubi stare wiadomości zamiast blokować resztę.
- **`EventLog`**: bufor cykliczny (np. 1000 wpisów: czas, poziom, źródło, treść, actor). Jest też handlerem `logging`, więc logi trafiają jednocześnie do journald i do UI.
- **`Application`**: punkt kompozycji (composition root). Na podstawie `Settings` tworzy obiekty i wstrzykuje zależności przez konstruktory. `start()` uruchamia je od dołu (transport, link, reconciler, kamera, serwer WWW), `stop()` zatrzymuje w odwrotnej kolejności (SIGTERM z systemd).
  Tryb `--sim` podmienia tylko `SerialTransport → SimTransport` i kamerę na `FakeCamera`; reszta kodu jest identyczna.

### 4.6 `camera`: obraz

Kamera działa **bez przerwy**, niezależnie od tego, czy ktoś ogląda stronę, bo z tych samych klatek będzie korzystać analiza obrazu.
Kamerę CSI może otworzyć tylko jeden proces, więc jej właścicielem jest aplikacja `feeder`, a pozostali odbiorcy dostają klatki od niej.

Picamera2 daje z jednego sensora dwa strumienie naraz. Skalowanie robi sprzętowy ISP, bez kosztu CPU:

| Strumień | Przykładowa rozdzielczość | Format | Do czego |
|---|---|---|---|
| `main` | 1920×1080, 15 fps | RGB888 | wycinki ptaków do klasyfikacji, zdjęcia |
| `lores` | 640×360, 15 fps | YUV420 | podgląd na stronie, detekcja ruchu, detektor |

```mermaid
classDiagram
    class Camera {
        <<abstract>>
        +start(hub: FrameHub)
        +stop()
        +info() CameraInfo
    }
    class Picamera2Camera
    class FakeCamera
    class CameraFrame {
        <<dataclass>>
        +seq: int
        +timestamp: float
        +main: ndarray
        +lores: ndarray
    }
    class FrameHub {
        +add_sink(sink: FrameSink)
        +publish(frame: CameraFrame)
        +fps: float
    }
    class FrameSink {
        <<abstract>>
        +offer(frame: CameraFrame)
    }
    class MjpegPreview {
        +viewers: int
        +subscribe() AsyncIterator~bytes~
    }
    class SharedMemorySink {
        +offer(frame: CameraFrame)
    }
    Camera <|-- Picamera2Camera
    Camera <|-- FakeCamera
    Camera --> FrameHub : publish
    FrameHub o-- FrameSink
    FrameSink <|-- MjpegPreview
    FrameSink <|-- SharedMemorySink
    FrameHub ..> CameraFrame
```

- **Kamera nigdy nie czeka na odbiorców.** `FrameSink.offer()` tylko podmienia „najnowszą klatkę” odbiorcy i budzi jego wątek. Zajęty odbiorca pomija klatki zamiast je kolejkować, więc wolna przeglądarka ani wolny model nie spowalniają kamery ani siebie nawzajem.
- **`MjpegPreview` koduje JPEG tylko wtedy, gdy ktoś ogląda** (licznik widzów). Kamera działa zawsze, ale Pi 5 nie ma sprzętowego kodera JPEG ani H.264; kodowanie bez widzów marnowałoby CPU potrzebne później do analizy. Kodowanie `lores` (YUV420 przez `simplejpeg`) przy 10 fps to niewielki ułamek jednego rdzenia.
- `SharedMemorySink` (później) kopiuje klatki do bufora w `multiprocessing.shared_memory`, z którego czyta proces `vision` (§12).
- `Picamera2Camera`: pętla `capture_request()` w osobnym wątku, `make_array("main")` / `make_array("lores")`, `release()`. Po błędzie kamery: zdarzenie w logu i ponowny start z odstępem.
- Camera Module 3 ma autofokus. Przy ptakach blisko obiektywu lepiej ustawić stałą ostrość (`AfMode` ręczny + `LensPosition`) niż ciągły AF, który „pływa” przy ruchu.

### 4.7 `console`: terminal komend

Wzorzec Command z rejestrem:

```python
class ConsoleCommand(ABC):
    name: str
    usage: str
    help: str

    @abstractmethod
    async def execute(self, args: list[str], ctx: CommandContext) -> ConsoleOutput: ...

class Console:
    def __init__(self, service: FeederService, commands: Iterable[ConsoleCommand]): ...
    async def execute(self, line: str, actor: str) -> ConsoleOutput:  # shlex.split, dispatch
    def completions(self) -> list[str]: ...
```

`ConsoleOutput` to lista linii z poziomem (`info`, `ok`, `warn`, `error`), które frontend koloruje. Komendy nie znają WebSocketu; konsolę da się testować samym `pytest`.

Zestaw komend:

| Komenda | Działanie |
|---|---|
| `help [komenda]` | lista komend albo opis jednej |
| `status` | ostatni STATUS w czytelnej formie + stan łącza + czy STM jest zgodny z konfiguracją |
| `cmd spin` | dodatkowa porcja (`CMD_SPIN`), tyle sekwencji, ile `config rev` |
| `cmd spin N` | porcja do przodu z `N` sekwencji (1–10), tylko ten raz (`CMD_SPIN` z kierunkiem 0 i `n = N`) |
| `cmd spin -N` | `N` pełnych obrotów wstecz (1–10), np. do odblokowania podajnika. Przycisk FEED i harmonogram zawsze kręcą do przodu |
| `cmd unjam [S]` | odblokowanie podajnika przez `S` s (1–600, domyślnie 60): ⅓ obrotu wstecz, ⅔ do przodu (`CMD_UNJAM`). Przerywa bieżącą porcję, sypie trochę karmy; STATUS pokazuje `UNJAMMING` |
| `cmd stop` | zatrzymanie silnika, czyszczenie kolejki i przerwanie odblokowywania (`CMD_STOP`) |
| `cmd sync` | wymuszony `TIME_SYNC` (z ostrzeżeniem w oknie ochronnym) |
| `config` | pożądana konfiguracja i różnice względem STM |
| `config times 08:00 13:00 18:00` | nowe godziny karmienia: wysłane od razu do STM z jego odpowiedzią (ACK/NACK), zapisane, o ile STM ich nie odrzuci |
| `config rev 2` | liczba sekwencji na porcję (liczba całkowita 1–10), tak samo jak wyżej |
| `config push` | ponowne wysłanie zapisanej konfiguracji (godziny + sekwencje) do STM |
| `link` | statystyki łącza: ramki, błędy CRC, zgubione STATUS, ponowienia, timeouty |
| `log [n] [--level warn]` | ostatnie zdarzenia |
| `camera` | stan kamery: rozdzielczość, fps, liczba widzów |
| `clear` | czyści ekran (obsługiwane w przeglądarce) |

Ważne: **ustawienia zmieniamy przez `config`, nie przez surowe komendy.** Gdyby terminal wysłał `CMD_SET_REVOLUTION` bezpośrednio, reconciler przy następnym STATUS przywróciłby wartość z konfiguracji. Dlatego `cmd` obejmuje tylko akcje jednorazowe (`spin`, `stop`, `sync`).

### 4.8 `web`: serwer

| Endpoint | Opis |
|---|---|
| `GET /` | strona (`static/index.html`) |
| `GET /api/state` | `FeederState.snapshot()`: status, łącze, konfiguracja, NTP, kamera |
| `GET /api/config`, `PUT /api/config` | odczyt i zmiana konfiguracji |
| `POST /api/actions/spin`, `/stop`, `/time-sync` | akcje (przyciski w UI) |
| `GET /api/events?limit=100` | dziennik zdarzeń |
| `GET /api/health` | do monitoringu: 200, gdy łącze `CONNECTED` |
| `GET /stream.mjpg` | podgląd MJPEG |
| `GET /api/vision/visits`, `GET /api/vision/stats` | (później) wizyty ptaków i statystyki |
| `POST /api/vision/visits` | (później) wyniki z analizy wykonanej na PC |
| `WS /ws` | kanał na żywo (niżej) |

Protokół WebSocket (JSON):

```jsonc
// serwer → klient
{"type": "hello",   "state": {...}, "events": [...], "commands": ["help", "status", ...]}
{"type": "state",   "data": {...}}            // pełny stan (jak GET /api/state) przy STATUS (~1 s),
                                              // zmianie stanu łącza i zmianie konfiguracji
{"type": "event",   "data": {"ts": "...", "level": "warn", "source": "reconciler", "message": "...", "actor": null}}
{"type": "console", "id": 7, "lines": [{"level": "ok", "text": "SPIN: ACK (seq 142, 1 send)"}], "clear": false}
{"type": "error",   "message": "..."}         // zła wiadomość od klienta; sesja trwa dalej
{"type": "vision",  "data": {"boxes": [...], "visit": {...}}}   // (później) nakładka na obraz

// klient → serwer
{"type": "console", "id": 7, "line": "cmd spin"}
```

`WebSocketHub` subskrybuje `EventBus`, rozsyła do wszystkich połączeń i wywołuje `Console.execute()` dla wiadomości `console`. Przeglądarka sama łączy się ponownie po zerwaniu (z rosnącym odstępem).
`actor` pochodzi z nagłówka `Tailscale-User-Login`, który dodaje `tailscale serve`.

---

## 5. Współbieżność

| Wątek | Co robi | Jak oddaje dane do pętli |
|---|---|---|
| główny (asyncio) | uvicorn, `StmLink`, parser, reconciler, heartbeat, WebSocket, MJPEG | — |
| `uart-reader` | blokujące `serial.read()` z timeoutem 50 ms | `loop.call_soon_threadsafe(link.on_bytes, data, time.monotonic())` |
| `camera` | pętla `capture_request()` Picamera2, przekazanie klatki do `FrameHub` | odbiorcy są nieblokujący (`offer()`) |
| `preview` | kodowanie JPEG, gdy są widzowie | `loop.call_soon_threadsafe(preview.publish, jpeg)` |
| proces `vision` (później) | analiza obrazu | klatki przez `multiprocessing.shared_memory`, wyniki przez `multiprocessing.Queue` → `EventBus` |

Czas przyjścia bajtów jest mierzony w wątku czytającym (`monotonic`), więc opóźnienie pętli nie psuje 50-milisekundowego timeoutu parsera.
Zapis do UART (najwyżej 47 B, kilka ms) jest wywoływany z pętli; to krótka operacja, ale można ją przenieść do `asyncio.to_thread`.

Analiza obrazu to osobny **proces**, nie wątek. Obciąża CPU godzinami, a GIL Pythona albo awaria biblioteki modelu nie mogą opóźnić heartbeatu do STM ani położyć serwera WWW.

---

## 6. Przepływy

### 6.1 Komenda z terminala

```mermaid
sequenceDiagram
    participant B as Przeglądarka
    participant W as WebSocketHub
    participant C as Console
    participant S as FeederService
    participant L as StmLink
    participant M as STM32

    B->>W: {"type":"console","id":7,"line":"cmd spin"}
    W->>C: execute("cmd spin", actor)
    C->>S: spin(actor)
    S->>L: send(Spin())
    L->>L: lock, seq = seq+1
    L->>M: AA 0A seq 00 CRC
    Note over L,M: brak odpowiedzi w 200 ms
    L->>M: ta sama ramka (ten sam SEQ)
    M-->>L: ACK seq
    L-->>S: CommandResult(ACK, attempts=2)
    S-->>C: wynik + zdarzenie w EventLog
    C-->>W: ConsoleOutput
    W-->>B: {"type":"console","id":7,"lines":[...]}
```

### 6.2 Uzgadnianie po resecie STM

```mermaid
sequenceDiagram
    participant M as STM32
    participant L as StmLink
    participant R as Reconciler
    participant CS as ConfigStore

    M-->>L: STATUS (time 00:00:05, feed_times = 0, rev 1.0)
    L-->>R: StatusMessage (przez EventBus)
    R->>CS: current
    R->>L: send(SetFeedTimes(08:00, 13:00, 18:00))
    L-->>R: ACK
    R->>L: send(SetRevolution(2))
    L-->>R: ACK
    R->>R: NTP OK? poza oknem ochronnym?
    R->>L: send(TimeSync(teraz))
    L-->>R: ACK
    M-->>L: STATUS (zgodny)
    Note over R: in_sync = true
```

---

## 7. Interfejs użytkownika

Kamera zajmuje środek i większość ekranu. Panel statusu jest po prawej, terminal na dole. Wszystkie teksty w aplikacji (UI, terminal, logi) są po angielsku.

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ Feeder   ● STM: connected   STM clock 14:23:05 / Pi 14:23:05   NTP ✓         │
├───────────────────────────────────────────────────────┬──────────────────────┤
│                                                       │ STATE                │
│                                                       │ ● WAITING            │
│                                                       │                      │
│                                                       │ SCHEDULE             │
│                                                       │ 08:00  13:00  18:00  │
│                  CAMERA PREVIEW                       │ next in 3h 37m       │
│                  (MJPEG, 16:9)                        │                      │
│                                                       │ PORTION  2 seq       │
│                                                       │                      │
│                                                       │ SENSORS [mm]         │
│                                                       │ 1 ▇▇▇▇▇▁▁   142      │
│                                                       │ 2 ▇▇▇▁▁▁▁    87      │
│  [⛶ fullscreen] [captures] [stats]     15 fps | 360p   │ ...                  │
│                                                       │ [ FEED ]  [ STOP ]   │
├───────────────────────────────────────────────────────┴──────────────────────┤
│ TERMINAL                                                         [ ▾ hide ]  │
│ feeder> status                                                               │
│ state=WAITING  time=14:23:05  rev=2     feed=08:00 13:00 18:00  sync=OK      │
│ feeder> cmd spin                                                             │
│ ✓ SPIN: ACK (seq 142, 1 send)                                                │
│ ! 14:23:07 reconciler: TIME_SYNC deferred (guard window 13:00)               │
│ feeder> _                                                                    │
└──────────────────────────────────────────────────────────────────────────────┘
```

- Układ: CSS Grid (`grid-template-areas: "header header" "camera status" "terminal terminal"`), kamera z `object-fit: contain`.
- Telefon (wąski ekran): kamera, pod nią status, pod nim terminal.
- Kamera: `<img src="/stream.mjpg">`, ponowne podłączenie po błędzie, pełny ekran przez Fullscreen API. Pod obrazem tylko trzy przyciski: **Fullscreen**, **Captures**, **Stats** (zdjęcia w pełnej rozdzielczości są w galerii, przycisk Download). Gdy karta jest w tle (`visibilitychange`), przeglądarka odłącza się od streamu, żeby nie zużywać łącza; kamera działa dalej.
- Później: nakładka `<canvas>` nad obrazem z ramkami wykrytych ptaków i nazwą gatunku oraz zakładka ze statystykami.
- Status: aktualizowany z WebSocketu; stan łącza kolorem (zielony / żółty / czerwony); wyraźny baner, gdy STM nie zgadza się z konfiguracją, NTP nie jest zsynchronizowany albo `logic_state = NO_HB`.
- Terminal: historia (↑/↓, zapisywana w `localStorage`), uzupełnianie Tab z listy komend z `hello`, kolorowanie poziomów, w terminalu widać też zdarzenia `warn`/`error`.
- Przyciski FEED / STOP wywołują to samo co `cmd spin` / `cmd stop`; FEED prosi o potwierdzenie.

---

## 8. Konfiguracja

Dwa rodzaje danych:

| | Plik | Kto zmienia |
|---|---|---|
| Ustawienia aplikacji (port, prędkość, kamera, host, ścieżki, timeouty) | `/etc/feeder/feeder.toml` | administrator, wymaga restartu |
| Konfiguracja karmnika (godziny, sekwencje na porcję) | `/var/lib/feeder/config.json` | użytkownik z UI / terminala, w locie |

```toml
# config/feeder.example.toml
[serial]
port = "/dev/ttyAMA0"       # Pi 5: UART0 na GPIO14/15, patrz §10
baudrate = 57600
reply_timeout_ms = 200
max_attempts = 3           # łączna liczba wysłań (pierwsze + 2 ponowienia)

[camera]
backend = "picamera2"      # picamera2 | fake
fps = 15
main_size = [1920, 1080]   # analiza, zdjęcia
lores_size = [640, 360]    # podgląd, detekcja ruchu
preview_fps = 10
jpeg_quality = 75

[vision]                   # (później)
enabled = false
mode = "local"             # local | remote (analiza na PC przez RTSP)

[web]
host = "127.0.0.1"
port = 8080

[storage]
data_dir = "/var/lib/feeder"
```

Ustawienia są ładowane przez `tomllib` (w bibliotece standardowej) do `dataclass`. Strefa czasowa systemu musi być ustawiona na `Europe/Warsaw` (STM dostaje czas lokalny).

---

## 9. Bezpieczeństwo i Tailscale

- Aplikacja słucha tylko na `127.0.0.1:8080`. Nie jest widoczna w LAN-ie ani w internecie.
- Wystawienie w tailnecie: `sudo tailscale serve --bg 8080`. Strona jest pod `https://<nazwa-raspi>.<tailnet>.ts.net`, z certyfikatem TLS. WebSocket i stream MJPEG działają przez to proxy.
- Konfiguracja `tailscale serve` jest zapisana pod pełną nazwą DNS maszyny. Po zmianie nazwy Raspi trzeba ją wystawić na nowo: `sudo tailscale serve reset && sudo tailscale serve --bg 8080` (inaczej przeglądarka dostaje błąd TLS `internal error`).
- `tailscale serve` dodaje nagłówki `Tailscale-User-Login` / `Tailscale-User-Name`. Aplikacja zapisuje je przy każdej komendzie („kto nakarmił”). Te nagłówki są wiarygodne tylko dlatego, że aplikacja nie przyjmuje połączeń z innych adresów niż localhost.
- Dostęp ograniczasz w ACL Tailscale. Dla urządzenia bez ekranu warto wyłączyć wygasanie klucza (Key expiry) w panelu Tailscale.
- Terminal wykonuje tylko komendy z rejestru, nigdy powłoki systemowej.
- Opcjonalnie, do debugowania w LAN-ie: `web.host = "0.0.0.0"`; wtedy nagłówki Tailscale trzeba ignorować.

---

## 10. Wdrożenie na Raspberry Pi

1. **UART na Pi 5 (inaczej niż w [raspi.md](raspi.md) §2, który opisuje Pi 3/4).**
   - Bluetooth ma na Pi 5 osobny UART, więc `dtoverlay=disable-bt` **nie jest potrzebne**.
   - Piny GPIO14/15 to UART0. Włącz go w `/boot/firmware/config.txt`: `dtparam=uart0=on`. Urządzenie: `/dev/ttyAMA0`.
   - `/dev/serial0` na Pi 5 wskazuje osobne złącze debug UART (`ttyAMA10`; potwierdzone na sprzęcie), dlatego w ustawieniach podaj wprost `/dev/ttyAMA0`. Sprawdź `ls -l /dev/serial* /dev/ttyAMA*`.
   - Konsola logowania nie może być na tym porcie (`raspi-config` → Interface → Serial Port: konsola wyłączona).
   - Test przed podłączeniem STM: zewrzyj GPIO14 z GPIO15 i sprawdź, czy wysłane bajty wracają (pętla zwrotna).
2. **Kamera:** Pi 5 ma mniejsze złącza CSI (22-pin), więc moduły kamer z gniazdem 15-pin potrzebują taśmy 22→15. Picamera2 jest w systemie (`python3-picamera2`). Sprawdzenie: `rpicam-hello --list-cameras`.
3. **Czas:** pobierany z internetu przez `systemd-timesyncd` (domyślnie włączony). `timedatectl set-timezone Europe/Warsaw`; `timedatectl` powinno pokazać `System clock synchronized: yes`.
   Pi 5 ma wbudowany zegar RTC. Z bateryjką w złączu BAT czas przetrwa restart bez internetu; aplikacja i tak czeka z `TIME_SYNC` na synchronizację NTP.
4. **Chłodzenie:** Active Cooler albo obudowa z wentylatorem. Kamera 24/7 i (później) analiza obrazu trzymają CPU pod stałym obciążeniem.
5. **Dysk:** zdjęcia, wycinki ptaków i ewentualne nagrania zapisuj na SSD (NVMe przez nakładkę M.2), nie na kartę SD, która zużywa się przy ciągłym zapisie.
6. **Diagnostyka:** `python -m feeder --check` sprawdza po kolei: ustawienia, katalog danych, `config.txt`/`cmdline.txt`, port szeregowy, odbiór STATUS od STM, NTP i strefę czasową, kamerę, port WWW i stan usługi. Każdy błąd ma podpowiedź, jak go naprawić.
7. **Instalacja jako usługa:** `sudo ./deploy/install.sh` z katalogu repozytorium (ponownie po każdym `git pull`):
   - pakiety apt `python3-venv`, `python3-picamera2`;
   - użytkownik systemowy `feeder` w grupach `dialout`, `video` (i `render`, `gpio`, jeśli istnieją);
   - venv `/opt/feeder/venv` z `--system-site-packages` (Picamera2, numpy i simplejpeg są z apt), instalacja `pip install <repo>` **bez** grup `[dev]`/`[camera]`, żeby pip nie podmienił numpy, pod które zbudowana jest Picamera2;
   - konfiguracja `/etc/feeder/feeder.toml` (tworzona z przykładu tylko, jeśli jej nie ma);
   - unit [deploy/feeder.service](../deploy/feeder.service): `Restart=always`, dane w `/var/lib/feeder` (`StateDirectory`), lekkie utwardzenie, które nie blokuje dostępu do UART i kamery;
   - skrypt tylko ostrzega o brakującym `dtparam=uart0=on` czy konsoli na UART, nigdy nie zmienia plików w `/boot`.
   Usunięcie: `sudo ./deploy/uninstall.sh` (konfiguracja i dane zostają; `--purge` usuwa wszystko). Logi: `journalctl -u feeder -f`.
8. **Tailscale:** `curl -fsSL https://tailscale.com/install.sh | sh`, `sudo tailscale up`, potem `sudo tailscale serve --bg 8080`. Strona jest pod `https://<nazwa-raspi>.<tailnet>.ts.net`; w panelu Tailscale wyłącz wygasanie klucza dla Raspi (Key expiry).
9. **Procedura testu na sprzęcie:** [hardware-test.md](hardware-test.md).

Raspi jest podłączone kablem do routera, więc adres w LAN-ie nie ma znaczenia: dostęp i tak idzie przez Tailscale.

---

## 11. Testy

| Poziom | Co | Narzędzia |
|---|---|---|
| jednostkowe: protocol | CRC (`123456789 → 0x29B1`), wszystkie przykładowe ramki z dokumentacji w obie strony, parser: śmieci przed SOF, `LEN > 32`, zły CRC, przerwa > 50 ms, ramka w kilku kawałkach | `pytest` |
| jednostkowe: domain | porównania w reconcilerze, różnica czasu przez północ, okno ochronne, karencja po ACK, walidacja konfiguracji | `pytest`, sztuczny zegar |
| integracyjne: link | z `StmSimulator`: ACK, NACK 1/2/3, zgubiona odpowiedź → ponowienie z tym samym SEQ, brak podwójnego wykonania `SPIN`, timeout po 3 próbach, zgubiony STATUS w statystykach | `pytest-asyncio` |
| integracyjne: scenariusze | reset symulatora → konfiguracja odtworzona; brak NTP → brak `TIME_SYNC`; `NO_HB` po zatrzymaniu heartbeatu | `pytest-asyncio` |
| kamera | `FrameHub` z `FakeCamera`: wolny odbiorca nie blokuje innych, JPEG kodowany tylko przy widzach | `pytest` |
| konsola i WWW | komendy konsoli, REST, WebSocket (`hello`, `console`) | `httpx`, `TestClient` FastAPI |
| przeglądarka (e2e) | prawdziwa strona w Chromium headless na aplikacji w `--sim`: brak błędów JS, połączenie WebSocket, terminal (historia ↑), galerie, statystyki, oznaczanie, układ na telefonie; zrzuty ekranu do `$FEEDER_SCREENSHOTS` | Playwright (`pip install playwright`, `playwright install chromium`; bez niego testy są pomijane) |
| ręczne na sprzęcie | lista kontrolna z etapu 8 | — |

Cały zestaw działa na PC/WSL bez sprzętu.

---

## 12. Analiza obrazu (etap późniejszy)

Na razie w kodzie zostają tylko punkty zaczepienia: kamera działa bez przerwy, `FrameHub` przyjmuje kolejnych odbiorców, strumień `main` w wysokiej rozdzielczości jest dostępny. Analizę dokładamy po etapie 9.

### 12.0 Krok 10.1: zbieranie zdjęć (zrobione)

Pierwszy krok działa bez modelu: `CaptureService` (wątek, odbiorca klatek z `FrameHub`) uruchamia
`MotionDetector` 5 razy na sekundę na kanale Y strumienia `lores`:

- **wykrywanie ruchu:** różnica z tłem (średnia krocząca) na obrazie zmniejszonym 4×; ruch to zmiana
  ≥ `min_area` obrazu przez `confirm_frames` kolejnych klatek; zmiana > `max_area` (chmura,
  automatyczna ekspozycja) resetuje tło i nie wyzwala zdjęć; nieruchomy obiekt (ptak siedzący bez
  ruchu, przestawiona miska) wtapia się w tło po ok. minucie;
- **zdarzenie:** kolejne klatki z ruchem tworzą jedno zdarzenie; w trakcie najwyżej jedno zdjęcie na
  `capture_interval_s`, do `max_per_event`; koniec po `quiet_s` bez ruchu, wpis w dzienniku zdarzeń;
- **zapis:** zdjęcie `main` (JPEG 90) + miniatura `lores` w `data_dir/captures/RRRR-MM-DD/`,
  metadane (czas, zdarzenie, wynik ruchu, ramka zmiany) w SQLite `captures.db`; po przekroczeniu
  `max_storage_gb` kasowane są najstarsze zdjęcia;
- **godziny pracy:** domyślnie cała doba, także w nocy (zwierzęta przy karmniku); `active_hours` może to ograniczyć, np. `"06:00-20:00"`;
- **dostęp:** galeria na stronie (przycisk Captures pod obrazem), `GET /api/captures`,
  `/captures/<id>.jpg`, komenda `captures` (`captures pause|resume`).

Konfiguracja w sekcji `[capture]` (domyślnie włączona). Zebrane zdjęcia to zbiór do kroków 10.2–10.3.

### 12.0b Krok 10.2: rozpoznawanie, co jest na zdjęciu (zrobione)

- **Model:** YOLO11n (Ultralytics, AGPL-3.0, wytrenowany na COCO: `bird`, `cat`, `dog`, ...),
  wyeksportowany do ONNX na PC skryptem [tools/export_yolo.sh](../tools/export_yolo.sh) i skopiowany
  do `/var/lib/feeder/models/yolo11n.onnx`; na Raspi działa przez `onnxruntime` na CPU.
- **`TaggingService`:** osobny wątek; każde zapisane zdjęcie trafia do kolejki, zdjęcia sprzed
  instalacji modelu są tagowane przy starcie (najnowsze najpierw). JPEG jest dekodowany od razu
  w mniejszej skali (libjpeg-turbo), wynik (etykieta, pewność, ramka) idzie do tabeli
  `detections` w `captures.db`. Pierwszy ptak/zwierzę w zdarzeniu daje wpis w logu
  (`motion event 12: bird (87%)`). Brak modelu lub `onnxruntime` wyłącza tylko tagowanie.
- **Retencja:** przy przekroczeniu limitu najpierw kasowane są zdjęcia, na których detektor nic
  nie znalazł, dopiero potem najstarsze.
- **UI:** przycisk **Captures** pod obrazem; w galerii filtry All / Animals / Birds,
  ramki z etykietą na miniaturach i na pełnym zdjęciu. Ramki na pełnym zdjęciu można ukryć
  (przycisk **Hide boxes**, klawisz `b` albo dotknięcie zdjęcia), żeby przyjrzeć się ptakowi;
  wybór zostaje przy przechodzeniu między zdjęciami, do wyjścia z podglądu. Terminal: `captures`, `captures birds`.
- **Konfiguracja:** sekcja `[detector]` (`model`, `confidence`, `threads`); `--check` sprawdza
  model i `onnxruntime`. `install.sh` instaluje `onnxruntime` z numpy przypiętym do wersji z apt.
- Migracja bazy: istniejące `captures.db` dostają kolumnę `analyzed` i tabelę `detections`
  (`PRAGMA user_version` = 1) bez utraty zdjęć.

### 12.0c Krok 10.4: statystyki wizyt (zrobione)

- **Wizyta:** zdarzenie ruchu z co najmniej jednym zdjęciem z wykrytym ptakiem; liczy się czas
  pierwszego takiego zdjęcia (lokalny). Wspólna logika: `feeder/vision/visit_stats.py`.
- **UI:** przycisk **Stats** pod obrazem: liczby (wizyty w okresie, dziś, najczęstsza godzina),
  wykres wizyt na dzień i rozkład w ciągu doby z liniami godzin karmienia; zakresy 7/14/30 dni,
  widok tabeli. Wykresy bez biblioteki (DOM), zgodnie z wytycznymi: jedna seria, słupki ≤ 24 px
  z zaokrągloną górą, słaba siatka, wartość tylko na najwyższym słupku, reszta w dymkach.
- **API/terminal:** `GET /api/stats?days=14&label=bird`, komenda `stats [DNI]` (histogram tekstowy).

### 12.0d Krok 10.3b: oznaczanie gatunków (zrobione)

Własny klasyfikator gatunków potrzebuje zdjęć ptaków z tego karmnika z podpisanym gatunkiem.
- **Galeria:** filtr **Unlabeled** i przycisk **Label birds** (tryb szybkiego oznaczania: zdjęcie
  po zdjęciu, automatyczne przejście dalej, klawisze 1–5 dla ostatnio używanych gatunków, `s` pomija).
  Przy kilku ptakach na zdjęciu oznacza się je po kolei: po wybraniu gatunku dla jednego ptaka
  jego etykieta zostaje (i jest od razu zapisana), aktywny staje się następny nieoznaczony, a do
  kolejnego zdjęcia przechodzi się dopiero, gdy wszystkie mają gatunek. Aktywny ptak to ten z
  podświetlonym wierszem; zmienia się go dotknięciem wiersza albo pola gatunku. W trybie oznaczania
  podgląd jest przybliżony na aktywnego ptaka: ramka plus margines połowy jej szerokości i wysokości
  z każdej strony (przy krawędzi wycinek jest przesuwany, nie zmniejszany); przycisk
  **Zoom / Whole photo** albo klawisz `z` przełącza na całe zdjęcie i z powrotem.
  Zdjęcie liczy się jako „do oznaczenia” (filtr Unlabeled, licznik „to label”), dopóki ma mniej
  etykiet niż wykrytych ptaków.
  W podglądzie zdjęcia każdy wykryty ptak ma numer na ramce i pole wyszukiwania gatunku: wpisuje
  się fragment nazwy polskiej lub łacińskiej, bez względu na wielkość liter i polskie znaki
  („zieba” → Zięba, „parus” → Bogatka); przed wpisaniem podpowiadane są typowe ptaki karmnika.
  Lista (`feeder/vision/species.py`): 233 gatunki lęgowe w Polsce + zimowi goście karmników (jer,
  jemiołuszka), nazwy **polskie i łacińskie**, oraz „Inny ptak”, „To nie ptak”. Identyfikatory to
  nazwy łacińskie (`parus_major`); etykiety z pierwszej, angielskiej listy migrują same (schemat 3).
  Wybór zapisuje się od razu.
- **Zakładka Species** w galerii: lista oznaczonych gatunków z liczbą zdjęć i paskiem
  (wykres słupkowy poziomy, od najczęstszego), pod nią wybór gatunku (lista rozwijana albo
  kliknięcie wiersza) i siatka wszystkich jego zdjęć. API: `photos_per_species` w
  `GET /api/labels` (zdjęcia, nie ptaki: zdjęcie z dwiema bogatkami liczy się raz) oraz
  `GET /api/captures?species=<id>` (nieznany gatunek → 422).
- **Dane:** tabela `labels` w `captures.db` (wersja schematu 2, migracja w miejscu): gatunek,
  ramka, autor (login Tailscale), czas. Retencja kasuje zdjęcia oznaczone dopiero na samym końcu.
- **Eksport:** przycisk **Export** / `GET /api/dataset.zip`: wycinki ptaków (ramka + 15%) w
  katalogach `<gatunek>/` i `labels.csv`, gotowe do trenowania klasyfikatora na PC (krok 10.3c).
- **Terminal:** `labels` (podsumowanie per gatunek).

### Diagnostyka detektora

`captures detect ID [MIN]` uruchamia detektor ponownie na zapisanym zdjęciu z niskim progiem
(domyślnie 0.05) i wypisuje wszystko, co model widzi (etykieta, pewność, ramka), bez zmiany
zapisanych tagów. Domyślny próg `[detector] confidence` = 0.25 (jak w Ultralytics).

### 12.1 Pipeline

```mermaid
flowchart LR
    L["lores 640×360"] --> MG["MotionGate<br/>różnica klatek"]
    MG -- "ruch" --> D["Detector<br/>YOLO, klasa bird"]
    D --> T["VisitTracker<br/>1 wizyta = 1 zdarzenie"]
    M["main 1920×1080"] --> CR["wycinek ptaka"]
    T --> CR
    CR --> C["SpeciesClassifier<br/>gatunek + pewność"]
    C --> V["VisitStore (SQLite)<br/>wizyty, statystyki"]
    CR --> DS["zbiór wycinków<br/>do douczania na PC"]
```

- **MotionGate:** tania różnica kolejnych klatek `lores`. Detektor rusza tylko, gdy coś się rusza, więc przez większość dnia CPU odpoczywa.
- **Detector:** mały model wykrywania obiektów (np. YOLO11n) szuka ptaków na `lores`. 2–5 analizowanych klatek na sekundę wystarcza, bo ptak siedzi w karmniku przez sekundy.
- **VisitTracker:** łączy detekcje z kolejnych klatek w jedną wizytę, żeby statystyka liczyła ptaki, a nie klatki.
- **SpeciesClassifier:** klasyfikuje wycinek z `main` (pełna rozdzielczość daje więcej szczegółów upierzenia). Gatunek wizyty to głosowanie z kilku najlepszych wycinków.
- **VisitStore:** SQLite z wizytami (początek, koniec, gatunek, pewność, najlepsze zdjęcie). Z tego statystyki: wizyty na gatunek, rozkład w ciągu dnia, związek z godzinami karmienia.
- **Zbiór wycinków:** zapisywane na SSD, służą do douczenia klasyfikatora na PC na ptakach z tego konkretnego karmnika.

`Detector` i `SpeciesClassifier` to klasy abstrakcyjne, więc model i silnik inferencji (NCNN, ONNX Runtime, Hailo) wymienia się bez zmian w reszcie aplikacji.

### 12.2 Gdzie liczyć: Raspi czy PC

| | Lokalnie na Pi 5 | Na PC |
|---|---|---|
| Źródło klatek | pamięć współdzielona, bez kodowania | strumień RTSP (H.264) z Raspi przez MediaMTX i Tailscale |
| Koszt na Raspi | inferencja | programowe kodowanie H.264 (Pi 5 nie ma sprzętowego kodera) |
| Działa przy wyłączonym PC | tak | nie |
| Wyniki | `VisitStore` na Raspi | `POST /api/vision/visits` do Raspi |

Ten sam kod `vision/pipeline.py` działa w obu trybach; różni się tylko źródło klatek (`SharedMemorySource` albo `RtspSource`). Statystyki zawsze są na Raspi.

**Rekomendacja: analiza lokalnie na Raspi, PC do trenowania modeli.** Pi 5 na samym CPU przetwarza mały detektor w tempie rzędu kilku–kilkunastu klatek na sekundę, a karmnik potrzebuje kilku. Gdyby to nie wystarczyło, nakładka AI HAT+ (Hailo) przejmuje inferencję i zwalnia CPU, bez zmian w architekturze.

---

## 13. Plan implementacji

Każdy etap kończy się działającym, przetestowanym kodem.

**Stan (2026-12-11):** etapy 0–9 zrobione i sprawdzone na sprzęcie (Pi 5, STM32, kamera ov5647,
dostęp z telefonu przez Tailscale). Etap 10: zrobione 10.1 (zdjęcia przy ruchu), 10.2 (detektor), 10.4 (statystyki), 10.3b (oznaczanie gatunków); dalej 10.3c (trening klasyfikatora na zebranych etykietach). Drobne otwarte sprawy:
czujniki wysyłają na razie surowe ADC (kalibracja do mm po stronie firmware). Sprawdzone na
sprzęcie: limit 3 porcji w kolejce obejmuje porcję w trakcie (czwarty `CMD_SPIN` dostaje NACK 3).

| # | Etap | Zawartość | Gotowe, gdy |
|---|---|---|---|
| 0 | Szkielet | `pyproject.toml`, struktura pakietu, `Settings`, logowanie, `Application` z pustym start/stop, `pytest`, `ruff` | `python -m feeder --sim` startuje i kończy się czysto na Ctrl+C |
| 1 | Protokół | `frame.py`, `parser.py`, `messages.py` | testy na wszystkich przykładowych ramkach z [raspi.md](raspi.md) przechodzą |
| 2 | Symulator i łącze | `Transport`, `SimTransport`, `StmSimulator`, `StmLink` (SEQ, retry, heartbeat, statystyki, `LinkState`), `EventBus`, `EventLog` | testy integracyjne łącza przechodzą; w logu widać STATUS co 1 s z symulatora |
| 3 | Logika karmnika | `ConfigStore`, `SystemClock`, `Reconciler`, `FeederState`, `FeederService` | reset symulatora → po ≤ 2 s konfiguracja odtworzona; testy okna ochronnego i NTP |
| 4 | Konsola | `Console`, rejestr, komendy z §4.7 | testy konsoli; tymczasowo prosty REPL w terminalu (`python -m feeder --sim --repl`) |
| 5 | Serwer WWW | FastAPI, REST, `WebSocketHub`, statyczna strona „szkielet” | `curl /api/state`, komendy przez WebSocket działają |
| 6 | Kamera | `Camera`, `FakeCamera`, `FrameHub`, `MjpegPreview`, `/stream.mjpg`, potem `Picamera2Camera` (main + lores) | dwa okna przeglądarki jednocześnie pokazują obraz; kamera działa bez widzów, JPEG jest kodowany tylko przy widzach |
| 7 | Frontend | układ z §7, `ws.js`, `status.js`, `terminal.js`, `camera.js`, wersja mobilna | pełna obsługa w trybie `--sim` z PC |
| 8 | Raspi i sprzęt | konfiguracja z §10, `SerialTransport`, unit systemd, test z prawdziwym STM | lista kontrolna niżej |
| 9 | Tailscale | `tailscale serve`, zapis `actor` w zdarzeniach, ACL | strona działa z telefonu poza domem, w logu widać login |
| 10 | Analiza obrazu | §12: 10.1 zdjęcia przy ruchu, 10.2 detektor ptaków, 10.4 statystyki, 10.3b oznaczanie gatunków (**zrobione**); 10.3c trening i uruchomienie klasyfikatora gatunków | 10.3c: gatunek przy każdej wizycie |

Lista kontrolna etapu 8 (sprzęt):
- `link` pokazuje STATUS co 1 s, zero błędów CRC przez 10 minut;
- `cmd spin` → silnik robi jedną porcję; 4 × `cmd spin` szybko po sobie → czwarty dostaje NACK 3 (limit 3 porcji obejmuje porcję w trakcie; potwierdzone na sprzęcie);
- `cmd stop` w trakcie porcji zatrzymuje silnik;
- reset STM przyciskiem NRST → w ciągu kilku sekund konfiguracja i czas wracają;
- zatrzymanie aplikacji na > 5 s → STM pokazuje `NO_HB`, po starcie wraca do `WAITING`;
- restart aplikacji i od razu `cmd spin` → komenda wykonana (losowy SEQ działa);
- godzina karmienia ustawiona 2 minuty do przodu → karmienie odbywa się raz;
- restart Raspi bez internetu → UI pokazuje „brak NTP”, `TIME_SYNC` nie jest wysyłany;
- kamera działa 24 h bez przerwy, temperatura CPU stabilna (`vcgencmd measure_temp`), bez throttlingu (`vcgencmd get_throttled` = `0x0`).

Etapy 1–7 da się zrobić w całości na PC; sprzęt jest potrzebny dopiero w etapie 8. Etap 6 (kamera) jest niezależny od 2–4 i może iść równolegle.

---

## 14. Pytania otwarte

1. **Wyłączanie slotu karmienia:** firmware ma zawsze dokładnie 3 aktywne sloty, nie da się ustawić np. tylko 2 karmień dziennie. Obejście z [raspi.md](raspi.md) §4: dwa sloty na tę samą minutę dają jedno karmienie. Na razie UI wymaga 3 godzin; obsługę „wyłączonego” slotu można dodać później w `ConfigStore`.

---

## 15. Możliwe rozszerzenia

- Historia karmień w SQLite (kiedy, ręcznie czy z harmonogramu, kto) i wykres poziomu karmy z odczytów czujników.
- Zdjęcie z kamery zapisywane automatycznie przy każdym karmieniu.
- Powiadomienia (np. ntfy, Telegram) przy `EMPTY`, utracie łącza z STM albo nieudanym karmieniu.
- WebRTC (np. przez go2rtc lub MediaMTX) zamiast MJPEG, jeśli przepustowość przez Tailscale okaże się problemem.
- Watchdog systemd (`WatchdogSec` + `sd_notify`), żeby zawieszona aplikacja była restartowana.
