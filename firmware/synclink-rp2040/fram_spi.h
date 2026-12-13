#pragma once
#include "replay_store.h"
#include "hardware/spi.h"

namespace synclink {

// Four CY15B116QN chips form one 8 MiB address space. Each chip is 2 MiB.
class FramSpi : public Bytes {
public:
    bool begin();
    bool read(uint32_t offset, uint8_t* out, uint8_t size) override;
    bool write(uint32_t offset, const uint8_t* data, uint8_t size) override;
private:
    bool transfer(uint8_t chip, uint32_t address, uint8_t* data, uint8_t size, bool writing);
};
}  // namespace synclink
