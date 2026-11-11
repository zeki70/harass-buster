"""Pi sensor node with fake I2C devices. Real hardware is not covered here."""

import pytest

from tools.i2c_sensors import (
    Ads1115,
    Max30102,
    SensorMissing,
    parse_fifo,
    raw_to_counts,
)
from tools.pi_node import PPG_POLL_MS, SensorNode, sensor_openers


class FakeAds:
    """Answers like an ADS1115: a config write, then a conversion register read."""

    def __init__(self, raw=13200):
        self.raw = raw
        self.writes = []
        self.pointer = None

    def write(self, data):
        self.writes.append(bytes(data))
        self.pointer = data[0]

    def read(self, n):
        return (self.raw & 0xFFFF).to_bytes(2, "big")


class FakeMax:
    def __init__(self, part_id=0x15, samples=(), overflow=0):
        self.registers = {0xFF: part_id, 0x04: len(samples) % 32, 0x05: overflow, 0x06: 0}
        self.samples = list(samples)
        self.writes = []
        self.pointer = None

    def write(self, data):
        self.writes.append(bytes(data))
        self.pointer = data[0]
        if len(data) == 2 and data[0] not in (0x04, 0x05, 0x06):  # keep the test's FIFO contents
            self.registers[data[0]] = data[1]

    def read(self, n):
        if self.pointer == 0x07:
            return b"".join(fifo_sample(red, ir) for red, ir in self.samples)[:n]
        return bytes([self.registers.get(self.pointer, 0)])


def fifo_sample(red, ir):
    return red.to_bytes(3, "big") + ir.to_bytes(3, "big")


class BrokenBus:
    def write(self, data):
        raise OSError("remote I/O error")

    def read(self, n):
        raise OSError("remote I/O error")


# ---- conversions -----------------------------------------------------------
def test_raw_to_counts_uses_the_supply_voltage_as_full_scale():
    assert raw_to_counts(0, 3.3) == 0
    assert raw_to_counts(13200, 3.3) == pytest.approx(512, abs=1)  # 1.65 V
    assert raw_to_counts(26400, 3.3) == 1023


def test_raw_to_counts_stays_inside_the_protocol_range():
    assert raw_to_counts(-50, 3.3) == 0
    assert raw_to_counts(32767, 3.3) == 1023


def test_parse_fifo_keeps_18_bits_and_red_comes_first():
    data = fifo_sample(0xFC0001, 0x000002) + fifo_sample(3, 4)
    assert parse_fifo(data) == [(1, 2), (3, 4)]


def test_parse_fifo_rejects_partial_samples():
    with pytest.raises(ValueError):
        parse_fifo(b"\x00" * 7)


# ---- drivers ---------------------------------------------------------------
def test_ads_starts_a_single_shot_on_a0_then_reads_it():
    bus = FakeAds(raw=1234)
    ads = Ads1115(bus)
    ads.start_conversion()
    assert bus.writes[0] == bytes([0x01, 0xC3, 0x83])
    assert ads.read_result() == 1234


def test_ads_probe_fails_when_nothing_answers():
    with pytest.raises(OSError):
        Ads1115(BrokenBus()).probe()


def test_ads_reads_negative_values():
    assert Ads1115(FakeAds(raw=-5)).read_result() == -5


def test_max_rejects_a_wrong_part_id():
    with pytest.raises(SensorMissing):
        Max30102(FakeMax(part_id=0x11)).configure()


def test_max_configures_50hz_red_and_ir():
    bus = FakeMax()
    Max30102(bus).configure()
    assert bus.registers[0x09] == 0x03  # SpO2 mode: red and IR
    assert bus.registers[0x0A] & 0b00011100 == 0  # 50 samples per second


def test_max_reads_what_the_fifo_holds():
    samples, overflow = Max30102(FakeMax(samples=[(10, 20), (11, 21)])).read_samples()
    assert samples == [(10, 20), (11, 21)]
    assert overflow == 0


def test_max_drains_a_full_fifo_where_both_pointers_match():
    samples = [(i, 60000 + i) for i in range(32)]
    read, overflow = Max30102(FakeMax(samples=samples, overflow=4)).read_samples()
    assert read == samples
    assert overflow == 4


def test_max_reports_overflow():
    assert Max30102(FakeMax(overflow=3)).read_samples()[1] == 3


# ---- node ------------------------------------------------------------------
def make_node(ads=None, ppg=None):
    records = []

    def open_ads():
        if ads is None:
            raise SensorMissing("no ads")
        return Ads1115(ads)

    def open_ppg():
        if ppg is None:
            raise SensorMissing("no max")
        driver = Max30102(ppg)
        driver.configure()
        return driver

    return SensorNode(open_ads, open_ppg, 3.3, records.append), records


def run(node, until_ms, start_ms=0):
    for t in range(start_ms, until_ms, PPG_POLL_MS):
        node.tick(t)


def of_type(records, kind):
    return [r for r in records if r["type"] == kind]


def test_first_record_is_hello_and_seq_is_shared_and_gapless():
    node, records = make_node(ads=FakeAds(), ppg=FakeMax(samples=[(1, 60000)]))
    run(node, 500)
    assert records[0]["type"] == "hello"
    assert [r["seq"] for r in records] == list(range(len(records)))


def test_gsr_runs_at_10hz_and_stamps_the_conversion_start():
    node, records = make_node(ads=FakeAds())
    run(node, 1000)
    gsr = of_type(records, "gsr")
    assert len(gsr) == 10
    assert [r["device_ms"] for r in gsr[:3]] == [0, 100, 200]
    assert gsr[0]["adc"] == pytest.approx(512, abs=1)


def test_gsr_rate_does_not_drift_with_late_ticks():
    node, records = make_node(ads=FakeAds())
    for t in range(0, 10_000, 23):  # ticks that never land on a multiple of 100 ms
        node.tick(t)
    assert len(of_type(records, "gsr")) >= 99


def test_ppg_samples_are_spread_back_in_time():
    node, records = make_node(ppg=FakeMax(samples=[(1, 60001), (2, 60002), (3, 60003)]))
    node.tick(1000)
    ppg = of_type(records, "ppg")
    assert [r["device_ms"] for r in ppg] == [960, 980, 1000]
    assert (ppg[0]["ir"], ppg[0]["red"]) == (60001, 1)


def test_node_keeps_running_with_only_the_gsr_sensor():
    node, records = make_node(ads=FakeAds())
    run(node, 300)
    assert of_type(records, "gsr")
    assert [r["code"] for r in of_type(records, "status")] == ["max30102_not_found"]


def test_missing_sensor_is_retried_and_status_is_not_repeated_every_tick():
    node, records = make_node(ads=FakeAds())
    run(node, 12_000)
    assert len(of_type(records, "status")) <= 3


def test_read_error_reports_status_and_recovers_by_reopening():
    attempts = []

    def open_ads():
        attempts.append(1)
        return Ads1115(BrokenBus() if len(attempts) == 1 else FakeAds())

    records = []
    node = SensorNode(open_ads, lambda: (_ for _ in ()).throw(SensorMissing("x")), 3.3, records.append)
    run(node, 8000)
    assert "ads1115_io_error" in [r["code"] for r in of_type(records, "status")]
    assert of_type(records, "gsr")


def test_a_bus_that_cannot_open_only_affects_that_sensor():
    opened = []

    def open_bus(address):
        opened.append(address)
        if address == 0x57:
            raise OSError("device busy")
        return FakeAds()

    open_ads, open_max = sensor_openers(open_bus)
    open_ads()
    open_ads()
    with pytest.raises(OSError):
        open_max()
    assert opened.count(0x48) == 1  # retries reuse the handle, so nothing leaks


def test_fifo_overflow_is_reported():
    node, records = make_node(ppg=FakeMax(samples=[(1, 60000)], overflow=2))
    node.tick(0)
    assert "max30102_fifo_overflow" in [r["code"] for r in of_type(records, "status")]


def test_records_pass_the_server_schema():
    import json

    from server.schemas import parse_envelope

    node, records = make_node(ads=FakeAds(), ppg=FakeMax(samples=[(1, 60000)]))
    run(node, 300)
    envelope = {"v": 1, "device_id": "A", "boot_id": "A-1", "records": records}
    assert len(parse_envelope(json.dumps(envelope)).records) == len(records)
