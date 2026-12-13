#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "fram_spi.h"
#include "hardware/gpio.h"
#include "hardware/sync.h"
#include "hardware/uart.h"
#include "pico/stdlib.h"
#include "replay_store.h"

// UART0 GP0/GP1 connects to an external 3.3 V USB-UART bridge. GP2..5 are
// F-RAM chip selects, GP16/18/19 are SPI0, GP9 is the trigger output, and
// GP10..15 are the input bank. A pull-down keeps GP9 low through reset.
namespace {
constexpr uint8_t kOutput = 9;
constexpr uint8_t kInputFirst = 10;
constexpr uint8_t kInputLast = 15;
constexpr uint16_t kQueueSize = 256;
struct Pending {
    uint64_t pulse;
    uint64_t t_us;
    uint8_t kind;
    uint8_t channel;
    uint8_t level;
};
struct Input {
    bool enabled;
    uint8_t kind;
    char name[18];
};
synclink::FramSpi fram;
synclink::ReplayStore store(fram);
volatile Pending queue[kQueueSize];
volatile uint16_t head = 0, tail = 0;
volatile uint64_t pulse_count = 0;
volatile bool running = false, queue_fault = false;
Input inputs[6] = {};
uint8_t feedback_count = 0, ttl_count = 0;
uint32_t host_seq = 0, next_wire_seq = 0, tx_seq = 0;
uint32_t rate_mhz = 0, width_us = 0;
uint64_t arm_us = 0;
bool armed = false, stop_pending = false, storage_ready = false;
bool stream_paused = false, replay_requested = false, fault_reported = false;
uint32_t replay_seq = 0;
char incoming[160] = {}, tx_wire[128] = {};
size_t incoming_len = 0, tx_len = 0, tx_offset = 0;
repeating_timer_t pulse_timer;
alarm_id_t low_alarm = 0;

uint8_t crc8(const char* p, size_t size) {
    uint8_t crc = 0;
    for (size_t i = 0; i < size; ++i) {
        crc ^= static_cast<uint8_t>(p[i]);
        for (int bit = 0; bit < 8; ++bit)
            crc = static_cast<uint8_t>((crc << 1) ^ ((crc & 0x80) ? 0x07 : 0));
    }
    return crc;
}

bool stage(const char* body) {
    if (tx_len) return false;
    const size_t n = strlen(body);
    if (n + 5 >= sizeof(tx_wire)) return false;
    memcpy(tx_wire, body, n);
    snprintf(tx_wire + n, sizeof(tx_wire) - n, " *%02X\n", crc8(body, n));
    tx_len = n + 5;
    tx_offset = 0;
    return true;
}

void drain_uart() {
    while (tx_offset < tx_len && uart_is_writable(uart0))
        uart_putc_raw(uart0, tx_wire[tx_offset++]);
    if (tx_offset == tx_len && tx_len) {
        tx_offset = tx_len = 0;
        ++tx_seq;
    }
}

bool control(uint32_t seq, const char* kind, uint64_t value) {
    char body[96];
    snprintf(body, sizeof(body), "%lu %s %llu", static_cast<unsigned long>(seq),
             kind, static_cast<unsigned long long>(value));
    return stage(body);
}

void halt() {
    running = false;
    cancel_repeating_timer(&pulse_timer);
    if (low_alarm > 0) cancel_alarm(low_alarm);
    gpio_put(kOutput, 0);
}

void enqueue(uint8_t kind, uint8_t channel, uint8_t level, uint64_t pulse) {
    const uint16_t next = (head + 1) % kQueueSize;
    if (next == tail) {
        queue_fault = true;
        running = false;
        gpio_put(kOutput, 0);
        return;
    }
    queue[head] = {pulse, time_us_64(), kind, channel, level};
    head = next;
}

int64_t low_callback(alarm_id_t, void*) {
    gpio_put(kOutput, 0);
    low_alarm = 0;
    return 0;
}

bool pulse_callback(repeating_timer_t*) {
    if (!running || queue_fault) return false;
    gpio_put(kOutput, 1);
    const uint64_t pulse = pulse_count++;
    enqueue(1, 0, 1, pulse);
    low_alarm = add_alarm_in_us(width_us, low_callback, nullptr, true);
    if (low_alarm < 0) { queue_fault = true; gpio_put(kOutput, 0); return false; }
    return true;
}

void input_callback(uint gpio, uint32_t events) {
    if (!running || gpio < kInputFirst || gpio > kInputLast) return;
    const uint8_t channel = gpio - kInputFirst;
    const Input& in = inputs[channel];
    if (!in.enabled) return;
    const uint8_t level = (events & GPIO_IRQ_EDGE_RISE) ? 1 : 0;
    if (in.kind == 2 && !level) return;
    enqueue(in.kind, channel, level, pulse_count ? pulse_count - 1 : 0);
}

bool append_pending() {
    uint32_t saved = save_and_disable_interrupts();
    if (tail == head) { restore_interrupts(saved); return false; }
    const Pending p = {queue[tail].pulse, queue[tail].t_us, queue[tail].kind,
                       queue[tail].channel, queue[tail].level};
    tail = (tail + 1) % kQueueSize;
    restore_interrupts(saved);
    synclink::Event e{store.next_seq(), p.pulse,
                      p.t_us >= arm_us ? p.t_us - arm_us : 0,
                      p.kind, p.channel, p.level};
    if (!store.append(e)) { halt(); queue_fault = true; }
    return true;
}

bool event_wire(const synclink::Event& e) {
    char body[112];
    if (e.kind == 1)
        snprintf(body, sizeof(body), "%lu P %llu %llu",
                 static_cast<unsigned long>(e.seq),
                 static_cast<unsigned long long>(e.pulse),
                 static_cast<unsigned long long>(e.t_us));
    else if (e.kind == 2 || e.kind == 3) {
        if (e.channel >= 6 || !inputs[e.channel].enabled) return false;
        snprintf(body, sizeof(body), "%lu %c %s %llu %llu",
                 static_cast<unsigned long>(e.seq), e.kind == 2 ? 'F' : 'E',
                 inputs[e.channel].name,
                 static_cast<unsigned long long>(e.kind == 2 ? e.pulse : e.level),
                 static_cast<unsigned long long>(e.t_us));
    } else
        snprintf(body, sizeof(body), "%lu STATUS %llu %llu",
                 static_cast<unsigned long>(e.seq),
                 static_cast<unsigned long long>(e.pulse),
                 static_cast<unsigned long long>(e.t_us));
    return stage(body);
}

void pump() {
    drain_uart();
    if (tx_len || !storage_ready || !store.healthy() || stream_paused) return;
    if (replay_requested) { tx_seq = replay_seq; replay_requested = false; }
    if (tail != head) return;
    const uint32_t oldest = store.next_seq() - store.count();
    if (static_cast<uint32_t>(store.next_seq() - tx_seq) > store.count()) {
        char body[64];
        snprintf(body, sizeof(body), "%lu LOST %lu", static_cast<unsigned long>(tx_seq),
                 static_cast<unsigned long>(oldest));
        if (stage(body)) { replay_seq = oldest; replay_requested = true; }
        return;
    }
    if (tx_seq == store.next_seq()) return;
    synclink::Event e{};
    if (!store.at_seq(tx_seq, &e) || !event_wire(e)) {
        halt(); queue_fault = true;
    }
}

bool valid_name(const char* name) {
    const size_t size = strlen(name);
    if (!size || size > 17) return false;
    for (size_t i = 0; i < size; ++i)
        if (!((name[i] >= 'A' && name[i] <= 'Z') ||
              (name[i] >= 'a' && name[i] <= 'z') ||
              (name[i] >= '0' && name[i] <= '9') || name[i] == '_')) return false;
    return true;
}

void handle(char* line) {
    char* star = strstr(line, " *");
    if (!star || strlen(star) != 5 || star[4] != '\n') return;
    const uint8_t expected = static_cast<uint8_t>(strtoul(star + 2, nullptr, 16));
    if (crc8(line, star - line) != expected) return;
    *star = 0;
    char* save = nullptr;
    char* seq_text = strtok_r(line, " ", &save);
    char* kind = strtok_r(nullptr, " ", &save);
    if (!seq_text || !kind) return;
    char* end = nullptr;
    const uint32_t seq = strtoul(seq_text, &end, 10);
    if (*end) return;
    if (!strcmp(kind, "HELLO") && seq == 0) host_seq = 0;
    if (seq != host_seq) return;
    ++host_seq;
    if (!strcmp(kind, "HELLO")) {
        // HELLO during RUN suspends transmission until replay resumes.
        while (tx_len) drain_uart();
        if (armed) stream_paused = true;
        char body[96];
        const uint32_t reply_seq = armed ? tx_seq : next_wire_seq;
        snprintf(body, sizeof(body), "%lu HELLO 1.0 1000000 64 armed=%u %s",
                 static_cast<unsigned long>(reply_seq), armed ? 1 : 0,
                 storage_ready ? "rp2040-4xcy15b116qn" : "NOFRAM");
        if (stage(body) && !armed) ++next_wire_seq;
    } else if (!strcmp(kind, "CFG")) {
        char* direction = strtok_r(nullptr, " ", &save);
        char* pin_text = strtok_r(nullptr, " ", &save);
        char* role = strtok_r(nullptr, " ", &save);
        char* param1 = strtok_r(nullptr, " ", &save);
        char* param2 = strtok_r(nullptr, " ", &save);
        if (!direction || !pin_text || !role || strncmp(role, "role=", 5) || armed) return;
        const unsigned pin = strtoul(pin_text, nullptr, 10);
        if (!strcmp(direction, "OUT") && pin == kOutput &&
            !strcmp(role, "role=trigger") && param1 && param2 &&
            !strncmp(param1, "rate_mhz=", 9) && !strncmp(param2, "width_us=", 9)) {
            const uint32_t rate = strtoul(param1 + 9, nullptr, 10);
            const uint32_t width = strtoul(param2 + 9, nullptr, 10);
            if (rate >= 4000 && rate <= 500000 && width >= 4 && width <= 65535 &&
                static_cast<uint64_t>(width) * rate < 1000000000ULL) {
                rate_mhz = rate; width_us = width;
            }
        } else if (!strcmp(direction, "IN") && pin >= kInputFirst &&
                   pin <= kInputLast) {
            const uint8_t channel = pin - kInputFirst;
            if (inputs[channel].enabled) return;
            const char* name = nullptr;
            uint8_t input_kind = 0;
            if (!strncmp(role + 5, "feedback_", 9)) {
                name = role + 14; input_kind = 2;
                if (feedback_count >= 4) return;
            } else if (!strncmp(role + 5, "ttl_", 4)) {
                name = role + 9; input_kind = 3;
                if (ttl_count >= 2) return;
            }
            if (!name || !valid_name(name)) return;
            inputs[channel].enabled = true;
            inputs[channel].kind = input_kind;
            strcpy(inputs[channel].name, name);
            if (input_kind == 2) ++feedback_count; else ++ttl_count;
            gpio_set_irq_enabled_with_callback(pin,
                GPIO_IRQ_EDGE_RISE | GPIO_IRQ_EDGE_FALL, true, input_callback);
        }
    } else if (!strcmp(kind, "ARM")) {
        if (!storage_ready || !rate_mhz || armed || !store.arm(next_wire_seq)) return;
        halt();
        uint32_t saved = save_and_disable_interrupts();
        head = tail = 0; pulse_count = 0; queue_fault = false;
        restore_interrupts(saved);
        arm_us = time_us_64();
        tx_seq = next_wire_seq;
        tx_len = tx_offset = 0;
        armed = true; stop_pending = false; stream_paused = false;
        replay_requested = false; fault_reported = false;
    } else if (!strcmp(kind, "RUN")) {
        if (!armed || running || queue_fault || !store.healthy()) return;
        const int32_t period_us = static_cast<int32_t>(1000000000ULL / rate_mhz);
        running = add_repeating_timer_us(-period_us, pulse_callback, nullptr, &pulse_timer);
    } else if (!strcmp(kind, "STOP")) {
        halt();
        if (armed) stop_pending = true;
    } else if (!strcmp(kind, "REPLAY")) {
        char* requested = strtok_r(nullptr, " ", &save);
        if (requested) {
            replay_seq = strtoul(requested, nullptr, 10);
            replay_requested = true; stream_paused = false;
        }
    } else if (!strcmp(kind, "STATUS")) {
        if (armed && store.healthy()) {
            while (append_pending()) {}
            synclink::Event e{store.next_seq(), pulse_count, time_us_64() - arm_us, 4, 0, 0};
            if (!store.append(e)) { halt(); queue_fault = true; }
        } else if (control(next_wire_seq, "STATUS", 0)) ++next_wire_seq;
    }
}
}  // namespace

int main() {
    uart_init(uart0, 1000000);
    gpio_set_function(0, GPIO_FUNC_UART);
    gpio_set_function(1, GPIO_FUNC_UART);
    gpio_init(kOutput); gpio_put(kOutput, 0); gpio_set_dir(kOutput, GPIO_OUT);
    for (uint pin = kInputFirst; pin <= kInputLast; ++pin) {
        gpio_init(pin); gpio_set_dir(pin, GPIO_IN); gpio_pull_down(pin);
    }
    storage_ready = fram.begin();
    if (storage_ready) store.recover();
    while (true) {
        while (uart_is_readable(uart0)) {
            const char ch = uart_getc(uart0);
            if (incoming_len + 1 >= sizeof(incoming)) { incoming_len = 0; continue; }
            incoming[incoming_len++] = ch;
            if (ch == '\n') {
                incoming[incoming_len] = 0;
                handle(incoming);
                incoming_len = 0;
            }
        }
        for (int i = 0; i < 16 && append_pending(); ++i) {}
        pump();
        if (stop_pending && tail == head && !tx_len && tx_seq == store.next_seq()) {
            if (control(store.next_seq(), "TOTAL", pulse_count)) {
                next_wire_seq = store.next_seq() + 1;
                stop_pending = false; armed = false;
            }
        }
        if (queue_fault) {
            halt();
            if (!fault_reported && !tx_len && control(tx_seq, "FAULT", store.healthy() ? 1 : 2))
                fault_reported = true;
        }
        tight_loop_contents();
    }
}
