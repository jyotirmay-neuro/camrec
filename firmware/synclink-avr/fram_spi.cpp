#include "fram_spi.h"

#include <SPI.h>

namespace synclink {

namespace {
constexpr uint8_t kWren = 0x06;
constexpr uint8_t kWrite = 0x02;
constexpr uint8_t kRead = 0x03;
constexpr uint8_t kRdid = 0x9f;
constexpr uint8_t kRdsr = 0x05;
constexpr uint32_t kSpiHz = 4000000;
}  // namespace

void FramSpi::select(uint8_t opcode) {
    SPI.beginTransaction(SPISettings(kSpiHz, MSBFIRST, SPI_MODE0));
    digitalWrite(cs_, LOW);
    SPI.transfer(opcode);
}

void FramSpi::address(uint32_t offset) {
    SPI.transfer(static_cast<uint8_t>(offset >> 16));
    SPI.transfer(static_cast<uint8_t>(offset >> 8));
    SPI.transfer(static_cast<uint8_t>(offset));
}

void FramSpi::deselect() {
    digitalWrite(cs_, HIGH);
    SPI.endTransaction();
}

bool FramSpi::read(uint32_t offset, uint8_t* out, uint8_t size) {
    if (out == nullptr || offset > kFramBytes || size > kFramBytes - offset) return false;
    select(kRead);
    address(offset);
    for (uint8_t i = 0; i < size; ++i) out[i] = SPI.transfer(0);
    deselect();
    return true;
}

bool FramSpi::write(uint32_t offset, const uint8_t* data, uint8_t size) {
    if (data == nullptr || offset > kFramBytes || size > kFramBytes - offset) return false;
    select(kWren);
    deselect();
    select(kWrite);
    address(offset);
    for (uint8_t i = 0; i < size; ++i) SPI.transfer(data[i]);
    deselect();
    // WEL clears after WRITE. A stuck WEL or WIP indicates a failed transaction.
    select(kRdsr);
    uint8_t status = SPI.transfer(0);
    deselect();
    if (status & 0x03) return false;
    uint8_t check[32];
    if (size > sizeof(check) || !read(offset, check, size)) return false;
    for (uint8_t i = 0; i < size; ++i) if (check[i] != data[i]) return false;
    return true;
}

bool FramSpi::begin() {
    pinMode(cs_, OUTPUT);
    digitalWrite(cs_, HIGH);
    SPI.begin();
    select(kRdid);
    uint8_t id[9];
    for (uint8_t& byte : id) byte = SPI.transfer(0);
    deselect();
    // Exact CY15B116QN-40BKXI ID from the Infineon ordering table. Refuse
    // other densities, voltage grades and chips before touching user data.
    constexpr uint8_t expected[9] = {0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0xc2, 0x30, 0x03};
    for (uint8_t i = 0; i < 9; ++i) if (id[i] != expected[i]) return false;
    return true;
}

}  // namespace synclink
