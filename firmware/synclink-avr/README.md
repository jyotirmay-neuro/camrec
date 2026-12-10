# SyncLink AVR source

This source targets an Arduino Uno or ATmega328P Nano with an external
**CY15B116QN-40BKXI 16-Mbit SPI F-RAM**. The F-RAM retains the last 87,378
event records. At the configured limit of 200 pulses, four feedback inputs,
and two TTL inputs per second, 60 seconds requires 84,000 records.

The board has one trigger output and up to six edge inputs on D2–D9. D10 is
the F-RAM chip select; D11–D13 are SPI. A 5 V AVR requires a regulated 3.3 V
F-RAM supply and level shifting on signals into the chip. Add a 10 kΩ
pull-down to the trigger output so an AVR reset cannot produce a floating
trigger. Match the camera's electrical input and output requirements before
connecting it.

The F-RAM device ID is checked before arming. Each event and alternating
header has a CRC. A failed write, a corrupt replay read, or a full interrupt
queue stops the trigger output and reports a fault. The board never starts
pulsing until it receives a valid `ARM` followed by `RUN`.

The UART runs at 1 Mbaud. Serial writes are nonblocking while event records
are committed to F-RAM. This rate is sized for 200 pulses/s plus four
feedback and two TTL inputs at the allowed name lengths. An unavailable host
can still cause a replay gap after the ring wraps; the device reports `LOST`
with the first retained sequence. Confirm sustained throughput on the actual
USB bridge before relying on it for synced acquisition. On host serial
reconnection, `HELLO` reports whether the original armed run survived; the
host requests `STATUS` and replays from its last acknowledged sequence. A
reset board is treated as a clock reset and ends the synced run.

The source compiles for `arduino:avr:uno` with the Arduino AVR core. It has
**not** been tested on a physical board or camera. The manifest deliberately
lacks a verified binary hash, so `camrec flash` refuses to upload it. Board
timing, edge capture, 60-second serial replay, power interruption, and the
electrical wiring still need bench validation.

Source licence: [BSD-3-Clause](../../LICENSE). A distributed binary also
needs the applicable Arduino core and toolchain notices.
