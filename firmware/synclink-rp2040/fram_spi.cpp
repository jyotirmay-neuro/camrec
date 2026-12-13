#include "fram_spi.h"
#include "pico/stdlib.h"

namespace synclink {
namespace {
constexpr uint8_t kCs[4] = {2, 3, 4, 5};
constexpr uint32_t kChipBytes = 2UL * 1024UL * 1024UL;
void select(uint8_t chip) { gpio_put(kCs[chip], 0); }
void deselect(uint8_t chip) { gpio_put(kCs[chip], 1); }
}  // namespace

bool FramSpi::begin() {
    spi_init(spi0, 12 * 1000 * 1000);
    gpio_set_function(16, GPIO_FUNC_SPI);  // RX
    gpio_set_function(18, GPIO_FUNC_SPI);  // SCK
    gpio_set_function(19, GPIO_FUNC_SPI);  // TX
    for (auto pin : kCs) {
        gpio_init(pin);
        gpio_put(pin, 1);
        gpio_set_dir(pin, GPIO_OUT);
    }
    for (uint8_t chip = 0; chip < 4; ++chip) {
        const uint8_t cmd = 0x9F;  // RDID
        uint8_t id[9] = {};
        select(chip);
        spi_write_blocking(spi0, &cmd, 1);
        spi_read_blocking(spi0, 0, id, sizeof(id));
        deselect(chip);
        constexpr uint8_t expected[9] = {0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0xc2, 0x30, 0x03};
        for (uint8_t i = 0; i < sizeof(id); ++i)
            if (id[i] != expected[i]) return false;
    }
    return true;
}

bool FramSpi::transfer(uint8_t chip, uint32_t address, uint8_t* data, uint8_t size, bool writing) {
    if (chip >= 4 || address + size > kChipBytes) return false;
    const uint8_t cmd[4] = {static_cast<uint8_t>(writing ? 0x02 : 0x03),
                            static_cast<uint8_t>(address >> 16),
                            static_cast<uint8_t>(address >> 8),
                            static_cast<uint8_t>(address)};
    if (writing) {
        const uint8_t enable = 0x06;
        select(chip);
        spi_write_blocking(spi0, &enable, 1);
        deselect(chip);
    }
    select(chip);
    spi_write_blocking(spi0, cmd, sizeof(cmd));
    if (writing) spi_write_blocking(spi0, data, size);
    else spi_read_blocking(spi0, 0, data, size);
    deselect(chip);
    if (writing) {
        const uint8_t status_cmd = 0x05;
        uint8_t status = 0;
        select(chip);
        spi_write_blocking(spi0, &status_cmd, 1);
        spi_read_blocking(spi0, 0, &status, 1);
        deselect(chip);
        if (status & 0x03) return false;
        uint8_t check[32] = {};
        if (size > sizeof(check) || !transfer(chip, address, check, size, false)) return false;
        for (uint8_t i = 0; i < size; ++i) if (check[i] != data[i]) return false;
    }
    return true;
}

bool FramSpi::read(uint32_t offset, uint8_t* out, uint8_t size) {
    if (offset + size > kFramBytes) return false;
    while (size) {
        const uint8_t chip = offset / kChipBytes;
        const uint32_t within = offset % kChipBytes;
        const uint8_t count = static_cast<uint8_t>(
            (kChipBytes - within) < size ? kChipBytes - within : size);
        if (!transfer(chip, within, out, count, false)) return false;
        offset += count; out += count; size -= count;
    }
    return true;
}

bool FramSpi::write(uint32_t offset, const uint8_t* data, uint8_t size) {
    if (offset + size > kFramBytes) return false;
    while (size) {
        const uint8_t chip = offset / kChipBytes;
        const uint32_t within = offset % kChipBytes;
        const uint8_t count = static_cast<uint8_t>(
            (kChipBytes - within) < size ? kChipBytes - within : size);
        if (!transfer(chip, within, const_cast<uint8_t*>(data), count, true)) return false;
        offset += count; data += count; size -= count;
    }
    return true;
}
}  // namespace synclink
