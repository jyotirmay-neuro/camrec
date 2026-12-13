#include "../replay_store.h"

#include <cassert>
#include <cstring>
#include <vector>

class Memory final : public synclink::Bytes {
public:
    std::vector<uint8_t> bytes = std::vector<uint8_t>(synclink::kFramBytes, 0xff);
    bool fail_header = false;
    bool read(uint32_t offset, uint8_t* out, uint8_t size) override {
        if (offset + size > bytes.size()) return false;
        std::memcpy(out, bytes.data() + offset, size);
        return true;
    }
    bool write(uint32_t offset, const uint8_t* data, uint8_t size) override {
        if (offset + size > bytes.size()) return false;
        if (fail_header && offset < synclink::kHeaderBytes) return false;
        std::memcpy(bytes.data() + offset, data, size);
        return true;
    }
};

int main() {
    static_assert(synclink::kRequiredRecords == 60UL * synclink::kMaxPulseHz * 7,
                  "capacity calculation changed");
    static_assert(synclink::kCapacity > synclink::kRequiredRecords, "60 s not retained");
    Memory memory;
    synclink::ReplayStore store(memory);
    assert(!store.recover());
    assert(store.arm());
    for (uint32_t n = 0; n < synclink::kRequiredRecords; ++n) {
        synclink::Event e{n, n / 7, static_cast<uint64_t>(n) * 714, 1, 0, 1};
        assert(store.append(e));
    }
    assert(store.count() == synclink::kRequiredRecords);
    synclink::ReplayStore after_reset(memory);
    assert(after_reset.recover());
    assert(after_reset.next_seq() == synclink::kRequiredRecords);
    synclink::Event first{}, last{};
    assert(after_reset.at(0, &first));
    assert(after_reset.at(after_reset.count() - 1, &last));
    assert(first.seq == 0 && last.seq == synclink::kRequiredRecords - 1);
    assert(after_reset.at_seq(last.seq, &first) && first.seq == last.seq);
    assert(!after_reset.at_seq(last.seq + 1, &first));

    // The records are not regenerated from a nominal pulse period: F/E timestamps survive.
    assert(last.t_us == static_cast<uint64_t>(last.seq) * 714);
    memory.fail_header = true;
    assert(!after_reset.append({synclink::kRequiredRecords, 12000, 60000000, 2, 3, 1}));
    assert(!after_reset.healthy());
    assert(after_reset.next_seq() == synclink::kRequiredRecords);
    memory.fail_header = false;
    assert(!after_reset.append({synclink::kRequiredRecords, 12000, 60000000, 2, 3, 1}));
    synclink::ReplayStore torn(memory);
    assert(torn.recover());
    assert(torn.next_seq() == synclink::kRequiredRecords);
    memory.bytes[synclink::kHeaderBytes + 23] ^= 0x01;
    assert(!synclink::ReplayStore(memory).recover());

    Memory full_memory;
    synclink::ReplayStore full(full_memory);
    assert(full.arm());
    for (uint32_t n = 0; n < synclink::kCapacity; ++n)
        assert(full.append({n, n / 7, n * 714ULL, 1, 0, 1}));
    full_memory.fail_header = true;
    assert(!full.append({synclink::kCapacity, 1, 100000000, 1, 0, 1}));
    full_memory.fail_header = false;
    synclink::ReplayStore repaired(full_memory);
    assert(repaired.recover());
    assert(repaired.count() == synclink::kCapacity - 1);
    assert(repaired.at(0, &first) && first.seq == 1);
    assert(repaired.at(repaired.count() - 1, &last) && last.seq == synclink::kCapacity - 1);
    assert(repaired.append({synclink::kCapacity, 1, 100000000, 1, 0, 1}));
}
