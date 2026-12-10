#include "replay_store.h"

namespace synclink {

namespace {
constexpr uint32_t kMagic = 0x534C5231UL;  // SLR1

void put32(uint8_t* p, uint32_t n) {
    for (uint8_t i = 0; i < 4; ++i) p[i] = static_cast<uint8_t>(n >> (i * 8));
}
uint32_t get32(const uint8_t* p) {
    uint32_t n = 0;
    for (uint8_t i = 0; i < 4; ++i) n |= static_cast<uint32_t>(p[i]) << (i * 8);
    return n;
}
void put64(uint8_t* p, uint64_t n) {
    for (uint8_t i = 0; i < 8; ++i) p[i] = static_cast<uint8_t>(n >> (i * 8));
}
uint64_t get64(const uint8_t* p) {
    uint64_t n = 0;
    for (uint8_t i = 0; i < 8; ++i) n |= static_cast<uint64_t>(p[i]) << (i * 8);
    return n;
}
uint8_t crc8(const uint8_t* p, uint8_t size) {
    uint8_t crc = 0;
    for (uint8_t i = 0; i < size; ++i) {
        crc ^= p[i];
        for (uint8_t bit = 0; bit < 8; ++bit)
            crc = static_cast<uint8_t>((crc << 1) ^ ((crc & 0x80) ? 0x07 : 0));
    }
    return crc;
}
}  // namespace

ReplayStore::ReplayStore(Bytes& device)
    : device_(device), head_(0), count_(0), next_seq_(0), generation_(0), healthy_(true) {}

bool ReplayStore::read_header(uint32_t slot, uint8_t* h) {
    if (!device_.read(slot * 32, h, 32)) return false;
    return get32(h) == kMagic && crc8(h, 31) == h[31] &&
           get32(h + 8) < kCapacity && get32(h + 12) <= kCapacity;
}

bool ReplayStore::recover() {
    uint8_t a[32], b[32];
    bool va = read_header(0, a), vb = read_header(1, b);
    if (!va && !vb) { healthy_ = false; return false; }
    const uint8_t* h = !va ? b : !vb ? a :
                       static_cast<int32_t>(get32(b + 4) - get32(a + 4)) > 0 ? b : a;
    generation_ = get32(h + 4);
    head_ = get32(h + 8);
    count_ = get32(h + 12);
    next_seq_ = get32(h + 16);
    healthy_ = true;
    if (count_ != 0) {
        Event oldest{};
        if (!at(0, &oldest) || oldest.seq != next_seq_ - count_) {
            // A torn append while full overwrites only the oldest slot before
            // publishing the new header. The other capacity-1 records survive.
            if (count_ != kCapacity) { healthy_ = false; return false; }
            --count_;
            if (!at(0, &oldest) || oldest.seq != next_seq_ - count_) {
                healthy_ = false;
                return false;
            }
        }
    }
    return true;
}

bool ReplayStore::write_header() {
    uint8_t h[32] = {};
    put32(h, kMagic);
    put32(h + 4, generation_ + 1);
    put32(h + 8, head_);
    put32(h + 12, count_);
    put32(h + 16, next_seq_);
    h[31] = crc8(h, 31);
    if (!device_.write(((generation_ + 1) & 1) * 32, h, 32)) return false;
    ++generation_;
    return true;
}

bool ReplayStore::arm(uint32_t first_seq) {
    // ARM is the explicit destructive reset, including an uninitialised chip.
    const uint32_t old_head = head_, old_count = count_, old_next = next_seq_;
    head_ = count_ = 0;
    next_seq_ = first_seq;
    if (write_header()) { healthy_ = true; return true; }
    head_ = old_head; count_ = old_count; next_seq_ = old_next;
    healthy_ = false;
    return false;
}

bool ReplayStore::append(const Event& e) {
    if (!healthy_ || e.seq != next_seq_) return false;
    uint8_t r[kRecordBytes] = {};
    put32(r, e.seq);
    put64(r + 4, e.pulse);
    put64(r + 12, e.t_us);
    r[20] = e.kind;
    r[21] = e.channel;
    r[22] = e.level;
    r[23] = crc8(r, 23);
    if (!device_.write(kHeaderBytes + head_ * kRecordBytes, r, kRecordBytes)) {
        healthy_ = false;
        return false;
    }
    const uint32_t old_head = head_, old_count = count_, old_next = next_seq_;
    head_ = (head_ + 1) % kCapacity;
    if (count_ < kCapacity) ++count_;
    ++next_seq_;
    if (write_header()) return true;
    head_ = old_head; count_ = old_count; next_seq_ = old_next;
    healthy_ = false;
    return false;
}

bool ReplayStore::at(uint32_t oldest_index, Event* out) {
    if (out == nullptr || oldest_index >= count_) return false;
    uint32_t slot = (head_ + kCapacity - count_ + oldest_index) % kCapacity;
    uint8_t r[kRecordBytes];
    if (!device_.read(kHeaderBytes + slot * kRecordBytes, r, kRecordBytes) ||
        crc8(r, 23) != r[23]) return false;
    out->seq = get32(r);
    out->pulse = get64(r + 4);
    out->t_us = get64(r + 12);
    out->kind = r[20];
    out->channel = r[21];
    out->level = r[22];
    return true;
}

bool ReplayStore::at_seq(uint32_t seq, Event* out) {
    if (count_ == 0 || static_cast<uint32_t>(next_seq_ - seq) > count_) return false;
    return at(count_ - static_cast<uint32_t>(next_seq_ - seq), out) && out->seq == seq;
}

}  // namespace synclink
