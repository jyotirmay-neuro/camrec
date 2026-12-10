#pragma once

#include <Arduino.h>
#include "replay_store.h"

namespace synclink {

// CY15B116QN: 2 MiB, mode 0 SPI, 3-byte addresses. The board must provide a
// regulated 3.3 V supply and level shifting for a 5 V AVR's SPI/CS outputs.
class FramSpi final : public Bytes {
public:
    explicit FramSpi(uint8_t chip_select) : cs_(chip_select) {}
    bool begin();
    bool read(uint32_t offset, uint8_t* out, uint8_t size) override;
    bool write(uint32_t offset, const uint8_t* data, uint8_t size) override;
private:
    void select(uint8_t opcode);
    void address(uint32_t offset);
    void deselect();
    uint8_t cs_;
};

}  // namespace synclink
