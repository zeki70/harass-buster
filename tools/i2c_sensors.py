"""ADS1115 and MAX30102 over Linux /dev/i2c-N, standard library only.

UNVERIFIED on real hardware. Register values come from the datasheets and from ~/gsr.py on the Pi.
"""

from __future__ import annotations

import os
from typing import Protocol

I2C_DEVICE = "/dev/i2c-1"
I2C_SLAVE = 0x0703

ADS1115_ADDR = 0x48
ADS_REG_CONVERSION = 0x00
ADS_REG_CONFIG = 0x01
ADS_SINGLE_SHOT_A0 = bytes([0xC3, 0x83])  # AIN0-GND, +/-4.096 V, 128 SPS, single shot
ADS_FULL_SCALE_V = 4.096
ADS_RAW_FULL_SCALE = 32768
GSR_COUNTS_MAX = 1023  # same scale as a 10-bit ADC, so the server's GSR thresholds keep their meaning

MAX30102_ADDR = 0x57
MAX_REG_FIFO_WR = 0x04
MAX_REG_FIFO_OVF = 0x05
MAX_REG_FIFO_RD = 0x06
MAX_REG_FIFO_DATA = 0x07
MAX_REG_FIFO_CONFIG = 0x08
MAX_REG_MODE = 0x09
MAX_REG_SPO2 = 0x0A
MAX_REG_LED_RED = 0x0C
MAX_REG_LED_IR = 0x0D
MAX_REG_PART_ID = 0xFF
MAX_PART_ID = 0x15
MAX_MODE_RESET = 0x40
MAX_MODE_SPO2 = 0x03  # red and IR
MAX_FIFO_NO_AVERAGE = 0x00
MAX_SPO2_50HZ = 0b0_01_000_11  # 4096 nA range, 50 samples/s, 411 us pulses
MAX_LED_CURRENT = 0x24  # about 7 mA; tune with real fingers
MAX_FIFO_DEPTH = 32
MAX_SAMPLE_BYTES = 6
MAX_VALUE_MASK = 0x3FFFF  # 18-bit samples


class SensorMissing(RuntimeError):
    pass


class Bus(Protocol):
    def write(self, data: bytes) -> None: ...
    def read(self, n: int) -> bytes: ...


class LinuxI2c:
    """One device on the I2C bus."""

    def __init__(self, address: int, device: str = I2C_DEVICE) -> None:
        import fcntl  # Linux only; keeps this module importable on the development PC

        self._fd = os.open(device, os.O_RDWR)
        try:
            fcntl.ioctl(self._fd, I2C_SLAVE, address)
        except OSError:
            os.close(self._fd)
            raise

    def write(self, data: bytes) -> None:
        os.write(self._fd, data)

    def read(self, n: int) -> bytes:
        return os.read(self._fd, n)

    def close(self) -> None:
        os.close(self._fd)


def raw_to_counts(raw: int, vdd: float) -> int:
    """ADS1115 reading -> 0..1023, where 1023 means the sensor's supply voltage."""
    volts = raw * ADS_FULL_SCALE_V / ADS_RAW_FULL_SCALE
    return max(0, min(GSR_COUNTS_MAX, round(volts / vdd * GSR_COUNTS_MAX)))


def parse_fifo(data: bytes) -> list[tuple[int, int]]:
    """FIFO bytes -> (red, ir) pairs."""
    if len(data) % MAX_SAMPLE_BYTES:
        raise ValueError(f"FIFO read of {len(data)} bytes is not whole samples")
    samples = []
    for i in range(0, len(data), MAX_SAMPLE_BYTES):
        red = int.from_bytes(data[i : i + 3], "big") & MAX_VALUE_MASK
        ir = int.from_bytes(data[i + 3 : i + 6], "big") & MAX_VALUE_MASK
        samples.append((red, ir))
    return samples


class Ads1115:
    def __init__(self, bus: Bus) -> None:
        self._bus = bus

    def probe(self) -> None:
        """Raises OSError when nothing answers: opening the bus alone proves nothing."""
        self._bus.write(bytes([ADS_REG_CONFIG]))
        self._bus.read(2)

    def start_conversion(self) -> None:
        self._bus.write(bytes([ADS_REG_CONFIG]) + ADS_SINGLE_SHOT_A0)

    def read_result(self) -> int:
        self._bus.write(bytes([ADS_REG_CONVERSION]))
        return int.from_bytes(self._bus.read(2), "big", signed=True)


class Max30102:
    def __init__(self, bus: Bus) -> None:
        self._bus = bus

    def _get(self, register: int) -> int:
        self._bus.write(bytes([register]))
        return self._bus.read(1)[0]

    def _set(self, register: int, value: int) -> None:
        self._bus.write(bytes([register, value]))

    def configure(self) -> None:
        if self._get(MAX_REG_PART_ID) != MAX_PART_ID:
            raise SensorMissing("device at 0x57 is not a MAX30102")
        self._set(MAX_REG_MODE, MAX_MODE_RESET)
        self._set(MAX_REG_FIFO_CONFIG, MAX_FIFO_NO_AVERAGE)
        self._set(MAX_REG_SPO2, MAX_SPO2_50HZ)
        self._set(MAX_REG_LED_RED, MAX_LED_CURRENT)
        self._set(MAX_REG_LED_IR, MAX_LED_CURRENT)
        for register in (MAX_REG_FIFO_WR, MAX_REG_FIFO_OVF, MAX_REG_FIFO_RD):
            self._set(register, 0)
        self._set(MAX_REG_MODE, MAX_MODE_SPO2)

    def read_samples(self) -> tuple[list[tuple[int, int]], int]:
        """Returns the (red, ir) samples waiting in the FIFO and the overflow count."""
        overflow = self._get(MAX_REG_FIFO_OVF)
        waiting = (self._get(MAX_REG_FIFO_WR) - self._get(MAX_REG_FIFO_RD)) % MAX_FIFO_DEPTH
        if waiting == 0 and overflow:
            waiting = MAX_FIFO_DEPTH  # equal pointers also mean full; only reading frees it
        if waiting == 0:
            return [], overflow
        self._bus.write(bytes([MAX_REG_FIFO_DATA]))
        return parse_fifo(self._bus.read(waiting * MAX_SAMPLE_BYTES)), overflow
