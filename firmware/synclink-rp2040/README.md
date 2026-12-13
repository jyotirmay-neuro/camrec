# SyncLink RP2040 board

This source builds a SyncLink v1 trigger board for a Raspberry Pi Pico. It
generates one trigger signal, records four camera feedback inputs and two TTL
inputs, and retains event history in external F-RAM for replay after a serial
interruption.

**Physical validation is due.** No verified firmware binary is distributed.
`camrec flash` will refuse this pack until a tested binary and SHA-256 are
added to the manifest. See [hardware validation](../../docs/HARDWARE_VALIDATION.md).

## Connections

| Pico pin | Connection |
| --- | --- |
| GP0 / GP1 | UART0 TX / RX to a 3.3 V USB-UART bridge, 1 Mbaud |
| GP2–GP5 | Chip selects for four CY15B116QN 16-Mbit F-RAM chips |
| GP16 / GP18 / GP19 | SPI0 RX / SCK / TX, shared by the F-RAM chips |
| GP9 | Trigger output, with an external pull-down |
| GP10–GP15 | Four feedback and two TTL inputs |

The four chips provide 8 MiB. The shared replay ring holds 349,522 records.
At the 500 Hz cap, one pulse event and six input events per pulse require
210,000 records for 60 seconds. A full ring overwrites its oldest events and
reports a `LOST` range when replay cannot cover an outage.

The source uses GPIO interrupts for input edges and a timer for trigger pulses.
The interrupt queue is drained to F-RAM before serial transmission. A queue
overflow or storage failure drops the trigger output low and reports a fault.
Exact timing, input capture, UART throughput, storage integrity under power
loss, and reset behavior require bench measurement.

## Build

Install the Raspberry Pi Pico SDK and ARM toolchain, set `PICO_SDK_PATH`,
then run:

```sh
cmake -S firmware/synclink-rp2040 -B build/synclink-rp2040
cmake --build build/synclink-rp2040
```

The UF2 in the build folder is unqualified until the bench checks pass.
Use `serial://COM3?board=rp2040&trigger_pin=9&feedback_CAM123=10` on Windows,
or substitute the appropriate serial device path on Linux or macOS. The
numbered pins in the URL are GPIO numbers, and each camera needs its own
feedback pin.
