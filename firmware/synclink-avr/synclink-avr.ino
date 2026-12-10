#include <Arduino.h>
#include <avr/interrupt.h>
#include <stdlib.h>
#include <string.h>

#include "fram_spi.h"
#include "replay_store.h"

// Uno/Nano pin plan: D2..D9 are signal pins, D10 is F-RAM CS, D11..D13
// are hardware SPI. External trigger pull-down and 3.3 V level shifting are
// mandatory; this sketch never drives the 3.3 V F-RAM directly from 5 V SPI.
namespace {
constexpr uint8_t kFramCs = 10;
constexpr uint8_t kQueueSize = 32;
constexpr uint8_t kMaxInputs = 6;
constexpr uint8_t kMaxFeedback = 4;
constexpr uint8_t kMaxTtl = 2;

struct Pending {
    uint32_t t32;
    uint64_t pulse;
    uint8_t kind;
    uint8_t channel;
    uint8_t level;
};
struct Input {
    uint8_t pin;
    uint8_t kind;
    uint8_t last;
    char name[18];
};

synclink::FramSpi fram(kFramCs);
synclink::ReplayStore store(fram);
volatile Pending queue[kQueueSize];
volatile uint8_t qhead = 0, qtail = 0;
volatile uint64_t pulse_count = 0;
volatile bool queue_fault = false;
volatile bool running = false;
Input inputs[kMaxInputs] = {};
uint8_t input_count = 0, feedback_count = 0, ttl_count = 0;
uint8_t output_pin = 255;
uint32_t rate_mhz = 0;
uint16_t width_us = 0;
uint32_t host_seq = 0, next_wire_seq = 0, tx_seq = 0;
char tx_wire[112];
uint8_t tx_length = 0, tx_offset = 0;
bool replay_requested = false;
uint32_t replay_seq = 0;
uint32_t last_raw_us = 0;
uint64_t epoch_us = 0, arm_us = 0;
bool armed = false, stop_pending = false, storage_ready = false;
bool fault_reported = false;
bool stream_paused = false;
char incoming[160];
uint8_t incoming_len = 0;

uint8_t crc8(const char* bytes, uint8_t n) {
    uint8_t crc = 0;
    for (uint8_t i = 0; i < n; ++i) {
        crc ^= static_cast<uint8_t>(bytes[i]);
        for (uint8_t bit = 0; bit < 8; ++bit)
            crc = static_cast<uint8_t>((crc << 1) ^ ((crc & 0x80) ? 0x07 : 0));
    }
    return crc;
}

uint64_t extend_us(uint32_t raw) {
    if (raw < last_raw_us) epoch_us += 1ULL << 32;
    last_raw_us = raw;
    return epoch_us + raw;
}

bool append_text(char* out, uint8_t cap, uint8_t* n, const char* s) {
    while (*s) {
        if (*n + 1 >= cap) return false;
        out[(*n)++] = *s++;
    }
    out[*n] = 0;
    return true;
}

bool append_num(char* out, uint8_t cap, uint8_t* n, uint64_t value) {
    char reverse[21];
    uint8_t digits = 0;
    do { reverse[digits++] = static_cast<char>('0' + value % 10); value /= 10; } while (value);
    if (*n + digits >= cap) return false;
    while (digits) out[(*n)++] = reverse[--digits];
    out[*n] = 0;
    return true;
}

// Control replies use the same CRC-8/SMBUS framing as camrec.sync.synclink.
bool send_body(const char* body) {
    const uint8_t n = static_cast<uint8_t>(strlen(body));
    char wire[112];
    if (n + 5 >= sizeof(wire)) return false;
    memcpy(wire, body, n);
    const uint8_t crc = crc8(body, n);
    constexpr char hex[] = "0123456789ABCDEF";
    wire[n] = ' '; wire[n + 1] = '*';
    wire[n + 2] = hex[crc >> 4]; wire[n + 3] = hex[crc & 15];
    wire[n + 4] = '\n';
    // An unusually long 64-bit timestamp may exceed Uno's 63-byte TX FIFO.
    // In that case a blocking write is preferable to silently stalling forever.
    if (n + 5 <= 63 && Serial.availableForWrite() < n + 5) return false;
    return Serial.write(reinterpret_cast<const uint8_t*>(wire), n + 5) == n + 5;
}

// Stream bytes only when UART has room. Storage writes and interrupt-queue
// draining must never wait for a slow USB host to receive a line.
bool stage_body(const char* body) {
    if (tx_length) return false;
    const uint8_t n = static_cast<uint8_t>(strlen(body));
    if (n + 5 >= sizeof(tx_wire)) return false;
    memcpy(tx_wire, body, n);
    const uint8_t crc = crc8(body, n);
    constexpr char hex[] = "0123456789ABCDEF";
    tx_wire[n] = ' '; tx_wire[n + 1] = '*';
    tx_wire[n + 2] = hex[crc >> 4]; tx_wire[n + 3] = hex[crc & 15];
    tx_wire[n + 4] = '\n';
    tx_length = n + 5;
    tx_offset = 0;
    return true;
}

bool drain_uart() {
    if (!tx_length) return true;
    const int room = Serial.availableForWrite();
    if (room <= 0) return false;
    const uint8_t count = static_cast<uint8_t>(min(static_cast<int>(tx_length - tx_offset), room));
    tx_offset += static_cast<uint8_t>(Serial.write(
        reinterpret_cast<const uint8_t*>(tx_wire + tx_offset), count));
    if (tx_offset < tx_length) return false;
    tx_length = tx_offset = 0;
    ++tx_seq;
    return true;
}

bool send_control(uint32_t seq, const char* kind, uint64_t value) {
    char body[96] = {}; uint8_t n = 0;
    return append_num(body, sizeof(body), &n, seq) &&
           append_text(body, sizeof(body), &n, " ") &&
           append_text(body, sizeof(body), &n, kind) &&
           append_text(body, sizeof(body), &n, " ") &&
           append_num(body, sizeof(body), &n, value) && send_body(body);
}

void halt_output() {
    noInterrupts();
    TIMSK1 = 0;
    TCCR1B = 0;
    running = false;
    interrupts();
    if (output_pin != 255) digitalWrite(output_pin, LOW);
}

void queue_event(uint8_t kind, uint8_t channel, uint8_t level, uint32_t t32, uint64_t pulse) {
    const uint8_t next = static_cast<uint8_t>((qhead + 1) % kQueueSize);
    if (next == qtail) {
        queue_fault = true;
        TIMSK1 = 0;
        running = false;
        if (output_pin != 255) digitalWrite(output_pin, LOW);
        return;
    }
    queue[qhead] = {t32, pulse, kind, channel, level};
    qhead = next;
}

void scan_inputs() {
    const uint8_t port_d = PIND, port_b = PINB;
    for (uint8_t i = 0; i < input_count; ++i) {
        Input& in = inputs[i];
        const uint8_t level = in.pin <= 7 ? ((port_d >> in.pin) & 1) : ((port_b >> (in.pin - 8)) & 1);
        if (level == in.last) continue;
        in.last = level;
        if (in.kind == 2 && !level) continue;  // feedback: rising edge only
        queue_event(in.kind, i, level, micros(), pulse_count ? pulse_count - 1 : 0);
    }
}

bool input_pin(uint8_t pin) {
    return pin >= 2 && pin <= 9 && pin != output_pin;
}

bool add_input(uint8_t pin, uint8_t kind, const char* name) {
    if (!input_pin(pin) || input_count == kMaxInputs || strlen(name) > 17 || !*name || armed)
        return false;
    if ((kind == 2 && feedback_count == kMaxFeedback) || (kind == 3 && ttl_count == kMaxTtl))
        return false;
    for (uint8_t i = 0; i < input_count; ++i) if (inputs[i].pin == pin) return false;
    pinMode(pin, INPUT);
    Input& in = inputs[input_count++];
    in.pin = pin; in.kind = kind; in.last = digitalRead(pin);
    strcpy(in.name, name);
    if (kind == 2) ++feedback_count; else ++ttl_count;
    if (pin <= 7) { PCMSK2 |= _BV(pin); PCICR |= _BV(PCIE2); }
    else { PCMSK0 |= _BV(pin - 8); PCICR |= _BV(PCIE0); }
    return true;
}

bool configure_out(uint8_t pin, uint32_t hz_milli, uint32_t width) {
    if (armed || !input_pin(pin) || hz_milli < 4000 || hz_milli > 200000 ||
        width < 4 || width > 65535 || width >= 1000000000UL / hz_milli) return false;
    for (uint8_t i = 0; i < input_count; ++i) if (inputs[i].pin == pin) return false;
    if (output_pin != 255) digitalWrite(output_pin, LOW);
    output_pin = pin;
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
    rate_mhz = hz_milli;
    width_us = static_cast<uint16_t>(width);
    return true;
}

bool start_timer() {
    const uint32_t ticks = 250000000UL / rate_mhz;
    const uint32_t width_ticks = width_us / 4;
    if (ticks < 1250 || ticks > 65535 || width_ticks == 0 || width_ticks >= ticks) return false;
    noInterrupts();
    TCCR1A = 0;
    TCCR1B = 0;
    TCNT1 = 0;
    OCR1A = static_cast<uint16_t>(ticks - 1);
    OCR1B = static_cast<uint16_t>(width_ticks);
    TIFR1 = _BV(OCF1A) | _BV(OCF1B);
    TIMSK1 = _BV(OCIE1A) | _BV(OCIE1B);
    TCCR1B = _BV(WGM12) | _BV(CS11) | _BV(CS10);  // CTC, prescaler 64, 4 us/tick
    running = true;
    interrupts();
    return true;
}

bool append_pending() {
    noInterrupts();
    if (qtail == qhead) { interrupts(); return false; }
    const Pending p = {queue[qtail].t32, queue[qtail].pulse, queue[qtail].kind,
                       queue[qtail].channel, queue[qtail].level};
    qtail = static_cast<uint8_t>((qtail + 1) % kQueueSize);
    interrupts();
    const uint64_t absolute = extend_us(p.t32);
    const uint64_t stamp = absolute >= arm_us ? absolute - arm_us : 0;
    synclink::Event event{store.next_seq(), p.pulse, stamp, p.kind, p.channel, p.level};
    if (!store.append(event)) { halt_output(); queue_fault = true; }
    return true;
}

bool send_event(const synclink::Event& ev) {
    char body[96] = {}; uint8_t n = 0;
    if (!append_num(body, sizeof(body), &n, ev.seq) ||
        !append_text(body, sizeof(body), &n, ev.kind == 1 ? " P " :
                                               ev.kind == 2 ? " F " :
                                               ev.kind == 3 ? " E " : " STATUS ")) return false;
    if (ev.kind == 2 || ev.kind == 3) {
        if (ev.channel >= input_count ||
            !append_text(body, sizeof(body), &n, inputs[ev.channel].name) ||
            !append_text(body, sizeof(body), &n, " ")) return false;
    }
    if (!append_num(body, sizeof(body), &n, ev.kind == 3 ? ev.level : ev.pulse) ||
        !append_text(body, sizeof(body), &n, " ") ||
        !append_num(body, sizeof(body), &n, ev.t_us)) return false;
    return stage_body(body);
}

bool send_lost(uint32_t first_available) {
    char body[64] = {}; uint8_t n = 0;
    return append_num(body, sizeof(body), &n, tx_seq) &&
           append_text(body, sizeof(body), &n, " LOST ") &&
           append_num(body, sizeof(body), &n, first_available) && stage_body(body);
}

void pump_stream() {
    if (!storage_ready || !store.healthy()) return;
    if (!drain_uart()) return;
    if (stream_paused) return;
    if (replay_requested) {
        tx_seq = replay_seq;
        replay_requested = false;
    }
    // Keep the persistent queue ahead of UART, even during a replay.
    if (qtail != qhead) return;
    const uint32_t oldest = store.next_seq() - store.count();
    if (static_cast<uint32_t>(store.next_seq() - tx_seq) > store.count()) {
        if (send_lost(oldest)) {
            // A LOST line uses the skipped sequence number. The next event
            // resumes at the first retained record after the line is sent.
            replay_seq = oldest;
            replay_requested = true;
        }
        return;
    }
    if (tx_seq == store.next_seq()) return;
    synclink::Event event{};
    if (!store.at_seq(tx_seq, &event)) { halt_output(); queue_fault = true; return; }
    send_event(event);
}

void handle_line(char* line) {
    char* star = strstr(line, " *");
    if (star == nullptr || strlen(star) != 5 || star[4] != '\n') return;
    auto digit = [](char c) -> int8_t {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        return -1;
    };
    const int8_t hi = digit(star[2]), lo = digit(star[3]);
    if (hi < 0 || lo < 0 || crc8(line, static_cast<uint8_t>(star - line)) != (hi << 4 | lo)) return;
    *star = 0;
    char* seq_text = strtok(line, " ");
    char* kind = strtok(nullptr, " ");
    if (seq_text == nullptr || kind == nullptr) return;
    char* end = nullptr;
    const uint32_t seq = strtoul(seq_text, &end, 10);
    // A USB host can reopen the port without resetting this board. A fresh
    // client starts command numbering at zero and must be allowed to replay.
    if (!*end && !strcmp(kind, "HELLO") && seq == 0) host_seq = 0;
    if (*end || seq != host_seq) return;
    ++host_seq;
    if (!strcmp(kind, "HELLO")) {
        while (!drain_uart()) {}  // finish an in-flight line before the reply
        if (armed) stream_paused = true;  // retain events until the new host asks for replay
        char body[80] = {}; uint8_t n = 0;
        const char* uid = storage_ready ? "avr-cy15b116qn" : "NOFRAM";
        const uint32_t hello_seq = armed ? tx_seq : next_wire_seq;
        if (append_num(body, sizeof(body), &n, hello_seq) &&
            append_text(body, sizeof(body), &n, armed ? " HELLO 1.0 1000000 64 armed=1 " :
                                                  " HELLO 1.0 1000000 64 armed=0 ") &&
            append_text(body, sizeof(body), &n, uid) && send_body(body) && !armed) ++next_wire_seq;
    } else if (!strcmp(kind, "CFG")) {
        char* direction = strtok(nullptr, " ");
        char* pin_text = strtok(nullptr, " ");
        if (direction == nullptr || pin_text == nullptr) return;
        const uint8_t pin = static_cast<uint8_t>(strtoul(pin_text, nullptr, 10));
        char* role = strtok(nullptr, " ");
        char* param1 = strtok(nullptr, " ");
        char* param2 = strtok(nullptr, " ");
        if (role == nullptr || strncmp(role, "role=", 5)) return;
        if (!strcmp(direction, "OUT")) {
            if (strcmp(role, "role=trigger") || param1 == nullptr || param2 == nullptr ||
                strncmp(param1, "rate_mhz=", 9) || strncmp(param2, "width_us=", 9)) return;
            configure_out(pin, strtoul(param1 + 9, nullptr, 10), strtoul(param2 + 9, nullptr, 10));
        } else if (!strcmp(direction, "IN")) {
            if (!strncmp(role + 5, "feedback_", 9)) add_input(pin, 2, role + 14);
            else if (!strncmp(role + 5, "ttl_", 4)) add_input(pin, 3, role + 9);
        }
    } else if (!strcmp(kind, "ARM")) {
        if (!storage_ready || output_pin == 255 || running || !store.arm(next_wire_seq)) return;
        halt_output();
        noInterrupts(); qhead = qtail = 0; pulse_count = 0; queue_fault = false; interrupts();
        arm_us = extend_us(micros());
        tx_seq = next_wire_seq;
        tx_length = tx_offset = 0;
        replay_requested = false;
        stream_paused = false;
        armed = true;
        stop_pending = false;
        fault_reported = false;
    } else if (!strcmp(kind, "RUN")) {
        if (armed && !queue_fault && store.healthy()) start_timer();
    } else if (!strcmp(kind, "STOP")) {
        halt_output();
        if (armed) stop_pending = true;
    } else if (!strcmp(kind, "REPLAY")) {
        char* requested = strtok(nullptr, " ");
        if (requested) {
            replay_seq = strtoul(requested, nullptr, 10);
            replay_requested = true;
            stream_paused = false;
        }
    } else if (!strcmp(kind, "STATUS")) {
        if (armed && store.healthy()) {
            while (append_pending()) {}
            uint64_t total;
            noInterrupts(); total = pulse_count; interrupts();
            synclink::Event event{store.next_seq(), total, extend_us(micros()) - arm_us, 4, 0, 0};
            if (!store.append(event)) { halt_output(); queue_fault = true; }
        } else if (send_control(next_wire_seq, "STATUS", 0)) ++next_wire_seq;
    }
}

}  // namespace

ISR(TIMER1_COMPA_vect) {
    if (!running) return;
    digitalWrite(output_pin, HIGH);
    const uint64_t n = pulse_count++;
    queue_event(1, 0, 1, micros(), n);
}
ISR(TIMER1_COMPB_vect) {
    if (output_pin != 255) digitalWrite(output_pin, LOW);
}
ISR(PCINT0_vect) { if (running) scan_inputs(); }
ISR(PCINT2_vect) { if (running) scan_inputs(); }

void setup() {
    pinMode(kFramCs, OUTPUT);
    digitalWrite(kFramCs, HIGH);
    Serial.begin(1000000);
    storage_ready = fram.begin();
    if (storage_ready) store.recover();
    last_raw_us = micros();
}

void loop() {
    while (Serial.available()) {
        const char ch = static_cast<char>(Serial.read());
        if (incoming_len + 1 >= sizeof(incoming)) { incoming_len = 0; continue; }
        incoming[incoming_len++] = ch;
        if (ch == '\n') {
            incoming[incoming_len] = 0;
            handle_line(incoming);
            incoming_len = 0;
        }
    }
    for (uint8_t i = 0; i < 8 && append_pending(); ++i) {}
    noInterrupts();
    const bool empty = qtail == qhead;
    const uint32_t raw_now = micros();
    interrupts();
    if (empty) extend_us(raw_now);  // count 32-bit wraps even while ARMed but idle
    pump_stream();
    if (stop_pending && qtail == qhead && tx_seq == store.next_seq()) {
        uint64_t total;
        noInterrupts(); total = pulse_count; interrupts();
        if (send_control(store.next_seq(), "TOTAL", total)) {
            next_wire_seq = store.next_seq() + 1;
            stop_pending = false;
            armed = false;
        }
    }
    if (queue_fault) {
        halt_output();
        if (!fault_reported && !tx_length && send_control(tx_seq, "FAULT", store.healthy() ? 1 : 2))
            fault_reported = true;
    }
}
