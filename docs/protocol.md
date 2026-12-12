# Protokół Raspi <--> STM32

Raspi wysyła komendy, STM je wykonuje i co sekundę odsyła swój stan.

- UART 57600 8N1
- protokół binarny, liczby little-endian, `float` = 4 B, CRC-16

## Ramka

| SOF | TYPE | SEQ | LEN | PAYLOAD | CRC |
|---|---|---|---|---|---|
| `0xAA` | 1 B | 1 B | 1 B | `LEN` B (max 32) | 2 B |

- **SEQ**: numer komendy. Raspi zwiększa go o 1 przy każdej nowej komendzie, a STM odsyła ten sam numer w ACK/NACK.
  `STATUS` ma własny licznik STM (+1 przy każdym wysłaniu), żeby Raspi widziało zgubione ramki.
- **CRC**: liczone od `TYPE` do końca `PAYLOAD`.

## Wiadomości

| TYPE | Nazwa | Kierunek | Payload |
|---|---|---|---|
| 0 | `HEARTBEAT` | Raspi → STM | — |
| 1 | `STATUS` | STM → Raspi | patrz niżej |
| 2 | `ACK` | STM → Raspi | — |
| 3 | `NACK` | STM → Raspi | `u8` kod błędu |
| 4 | `TIME_SYNC` | Raspi → STM | `HH MM SS` (3 × `u8`) |
| 10 | `CMD_SPIN` | Raspi → STM | 0–2 B: `u8` kierunek (0 = do przodu, 1 = wstecz), `u8` n = liczba sekwencji 0–10 (0 = `revolution`). Brakujące pola: do przodu, `revolution` sekwencji |
| 11 | `CMD_SET_REVOLUTION` | Raspi → STM | `f32` liczba sekwencji na porcję, liczba całkowita 1–10 |
| 12 | `CMD_SET_FEED_TIMES` | Raspi → STM | 3 × `HH MM SS` (rano, południe, popołudnie) |
| 13 | `CMD_STOP` | Raspi → STM | — |
| 14 | `CMD_UNJAM` | Raspi → STM | `u16` czas w sekundach, 1–600 |

**STATUS** (25 B):

| Pole | Typ |
|---|---|
| `logic_state` | `u8` (0 WAITING, 1 FEEDING, 2 EMPTY, 3 NO_HB, 4 UNJAMMING) |
| `time` | 3 × `u8` |
| `feed_times` | 9 × `u8` |
| `revolution` | `f32` |
| `sensors` | 4 × `u16` [mm] |

**Kody NACK:** 1 = zła wiadomość (typ, którego STM nie przyjmuje, lub zła długość), 2 = zła wartość, 3 = zajęty (kolejka karmień pełna).

Porcja do przodu to `revolution` sekwencji (albo n z `CMD_SPIN`), a każda sekwencja to ¼ obrotu wstecz i 1 pełny obrót do przodu. Porcja wstecz to tyle samo pełnych obrotów wstecz.

`CMD_SPIN` to dodatkowa porcja, niezależna od harmonogramu. Jeśli silnik już pracuje, porcja czeka w kolejce i rusza zaraz po bieżącej. Kierunek inny niż 0 lub 1 albo n > 10 daje NACK 2. `CMD_STOP` zatrzymuje silnik, czyści kolejkę i przerywa odblokowywanie.

`CMD_UNJAM` przez zadany czas powtarza ⅓ obrotu wstecz i ⅔ obrotu do przodu. Przerywa bieżącą porcję (nie zostanie dokończona); porcje z kolejki ruszają po odblokowaniu. Czas 0 lub > 600 s daje NACK 2.

## Zasady ogólne

1. Każda komenda (`TIME_SYNC` i `CMD_*`) dostaje odpowiedź ACK albo NACK.
2. Brak odpowiedzi w ciągu 200 ms: Raspi ponawia komendę z **tym samym** SEQ. Łącznie najwyżej 3 wysłania (pierwsze + 2 ponowienia).
3. STM pamięta SEQ, typ i odpowiedź na ostatnią komendę. Jeśli dostanie ją ponownie (ten sam SEQ i typ), odsyła tę samą odpowiedź, ale komendy nie wykonuje drugi raz.
   Po 5 s bez żadnej ramki STM zapomina ostatnią komendę (Raspi mogło się zrestartować i zacząć SEQ od nowa).
4. Ramkę ze złym CRC STM ignoruje i nic nie odpowiada.
5. Raspi wysyła `HEARTBEAT` co 1 s. Jeśli przez 5 s nie przyjdzie żadna ramka, STM przechodzi w `NO_HB`.
6. STM wysyła `STATUS` co 1 s.

## Odbiór

Parser czyta bajt po bajcie i
czeka na `0xAA`, potem czyta `TYPE SEQ LEN`, potem `LEN` bajtów payloadu i 2 bajty CRC.
Jeśli `LEN > 32`, CRC się nie zgadza albo przerwa między bajtami przekroczy 50 ms, wraca do czekania na `0xAA`.

## Przykładowe ramki

| Opis | Bajty |
|---|---|
| `HEARTBEAT`, SEQ 1 | `AA 00 01 00 AD FF` |
| `TIME_SYNC` 12:34:56, SEQ 2 | `AA 04 02 03 0C 22 38 50 75` |
| `CMD_SET_REVOLUTION` 2.0, SEQ 3 | `AA 0B 03 04 00 00 00 40 C3 B5` |
| `ACK`, SEQ 3 | `AA 02 03 00 AF F7` |
| `CMD_SPIN`, SEQ 4 | `AA 0A 04 00 99 C7` |
| `CMD_SPIN` do przodu, SEQ 4 | `AA 0A 04 01 00 9A 03` |
| `CMD_SPIN` wstecz, SEQ 5 | `AA 0A 05 01 01 8B 24` |
| `CMD_SPIN` do przodu, n = 3, SEQ 6 | `AA 0A 06 02 00 03 38 2E` |
| `CMD_SPIN` wstecz, n = 2, SEQ 7 | `AA 0A 07 02 01 02 9C 7B` |
| `CMD_UNJAM` 60 s, SEQ 8 | `AA 0E 08 02 3C 00 FF 75` |
