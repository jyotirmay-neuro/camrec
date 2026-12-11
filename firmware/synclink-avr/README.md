# SyncLink AVR board

This folder contains source for a SyncLink trigger board based on an Arduino
Uno or ATmega328P Nano. The board can produce one trigger signal and observe
up to four camera feedback signals and two other TTL inputs.

**The firmware has not been tested on a physical board.** There is no
prebuilt, verified firmware file, so `camrec flash` will not upload it.
Complete the [hardware checks](../../docs/HARDWARE_VALIDATION.md) before
connecting it to an important recording.

## Parts and connections

The design requires an external **CY15B116QN-40BKXI 16-Mbit SPI F-RAM**.
The AVR's internal memory cannot hold the replay history. The F-RAM stores
87,378 event records. At 200 triggers per second, with one event per trigger
on each of six inputs, 60 seconds uses at most 84,000 records.

| Pins | Use |
| --- | --- |
| D2–D9 | One trigger output and up to six feedback or TTL inputs |
| D10 | F-RAM chip select |
| D11–D13 | Hardware SPI for the F-RAM |

Supply the F-RAM at **3.3 V** and level-shift the 5 V AVR's SPI signals to
the chip. Add a pull-down resistor to the trigger output so it stays low
while the AVR resets. Check the camera's electrical ratings and use suitable
isolation or buffering before wiring the trigger and feedback lines.

## How it communicates

The host and board use a 1 Mbaud serial link. The board does not emit
triggers until it has received `ARM` and `RUN`. It writes events to F-RAM
while recording, including during a temporary host serial outage. On
reconnection, camrec requests the events from its last received sequence.
If the outage outlasts the retained history, the board reports a `LOST`
range. A board reset ends the synced run.

A serial group profile supplies the board port and pin assignments, for
example `serial://COM3?trigger_pin=2&feedback_CAM123=3` on Windows.
The camera must also have its trigger and exposure-output lines configured
and qualified for sync.

The source can be opened and compiled with the Arduino AVR toolchain. Check
the device ID, pulse timing, input capture, serial throughput, replay, and
reset behaviour on the actual board before using a compiled image. The board
source is covered by the [camrec licence](../../LICENSE); a distributed
firmware binary also needs the notices required by its Arduino toolchain.
