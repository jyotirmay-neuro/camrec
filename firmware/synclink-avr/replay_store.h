// Persistent SyncLink replay ring for a 16-Mbit SPI F-RAM.
// Storage access is injected so the exact ring logic can be tested on a host.
#pragma once

#include <stdint.h>

namespace synclink {

#ifndef SYNCLINK_FRAM_BYTES
#define SYNCLINK_FRAM_BYTES (2UL * 1024UL * 1024UL)
#endif
#ifndef SYNCLINK_MAX_PULSE_HZ
#define SYNCLINK_MAX_PULSE_HZ 200UL
#endif
constexpr uint32_t kFramBytes = SYNCLINK_FRAM_BYTES;
constexpr uint32_t kHeaderBytes = 64;
constexpr uint8_t kRecordBytes = 24;
constexpr uint32_t kCapacity = (kFramBytes - kHeaderBytes) / kRecordBytes;
constexpr uint32_t kMaxPulseHz = SYNCLINK_MAX_PULSE_HZ;
constexpr uint32_t kMaxFeedback = 4;
constexpr uint32_t kMaxTtlInputs = 2;
constexpr uint32_t kRequiredRecords = 60UL * kMaxPulseHz *
                                      (1UL + kMaxFeedback + kMaxTtlInputs);
static_assert(kCapacity >= kRequiredRecords, "F-RAM cannot retain 60 seconds at cap");

struct Event {
    uint32_t seq;
    uint64_t pulse;
    uint64_t t_us;
    uint8_t kind;
    uint8_t channel;
    uint8_t level;
};

class Bytes {
public:
    virtual ~Bytes() {}
    virtual bool read(uint32_t offset, uint8_t* out, uint8_t size) = 0;
    virtual bool write(uint32_t offset, const uint8_t* data, uint8_t size) = 0;
};

class ReplayStore {
public:
    explicit ReplayStore(Bytes& device);
    bool recover();
    bool arm(uint32_t first_seq = 0);
    bool append(const Event& event);
    bool at(uint32_t oldest_index, Event* out);
    bool at_seq(uint32_t seq, Event* out);
    uint32_t count() const { return count_; }
    uint32_t next_seq() const { return next_seq_; }
    uint32_t capacity() const { return kCapacity; }
    bool healthy() const { return healthy_; }

private:
    bool write_header();
    bool read_header(uint32_t slot, uint8_t* header);
    Bytes& device_;
    uint32_t head_;
    uint32_t count_;
    uint32_t next_seq_;
    uint32_t generation_;
    bool healthy_;
};

}  // namespace synclink
