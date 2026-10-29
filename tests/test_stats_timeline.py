from server.schemas import GsrRecord, PpgRecord, StatusRecord
from server.stats import DeviceStats
from server.timeline import boot_offsets, device_series


def gsr(seq, ms, adc=400):
    return GsrRecord(type="gsr", seq=seq, device_ms=ms, adc=adc)


def test_sequence_gap_counts_missing():
    s = DeviceStats("A")
    for seq in (0, 1, 4, 5):
        s = s.observe("boot1", gsr(seq, seq * 100), 1000 + seq * 100)
    assert s.missing == 2
    assert s.seq_resets == 0
    assert s.summary(2000)["loss_ratio"] == round(2 / 6, 4)


def test_observe_does_not_mutate_previous_state():
    s0 = DeviceStats("A")
    s1 = s0.observe("boot1", gsr(0, 0), 1000)
    assert s0.counts == {} and s0.last_seq is None
    assert s1.counts == {"gsr": 1}


def test_new_boot_is_a_reset_not_a_gap():
    s = DeviceStats("A").observe("boot1", gsr(500, 5000), 10_000)
    s = s.observe("boot2", gsr(0, 10), 11_000)
    assert s.seq_resets == 1
    assert s.missing == 0
    assert s.clock_offset_ms == 11_000 - 10  # offset restarts with the new boot


def test_clock_offset_uses_least_delayed_sample():
    s = DeviceStats("A")
    s = s.observe("b", gsr(0, 0), 1_050)  # 50 ms network delay
    s = s.observe("b", gsr(1, 100), 1_110)  # 10 ms delay
    s = s.observe("b", gsr(2, 200), 1_400)  # 200 ms delay
    assert s.clock_offset_ms == 1_010


def test_contact_flags():
    s = DeviceStats("A").observe("b", PpgRecord(type="ppg", seq=0, device_ms=0, ir=1000), 1)
    assert s.ppg_contact is False
    s = s.observe("b", PpgRecord(type="ppg", seq=1, device_ms=1, ir=90_000), 2)
    assert s.ppg_contact is True
    s = s.observe("b", gsr(2, 2, adc=1023), 3)
    assert s.gsr_saturated is True
    s = s.observe("b", StatusRecord(type="status", seq=3, device_ms=3, code="max30102_not_found"), 4)
    assert s.last_status == "max30102_not_found"


def _row(boot, ms, recv, kind="gsr", **v):
    return {"boot_id": boot, "device_ms": ms, "recv_unix_ms": recv, "type": kind, **v}


def test_timeline_maps_device_clock_to_session_time():
    start = 1_000_000
    rows = [
        _row("b1", 0, start + 500, adc=1),  # offset = start + 500
        _row("b1", 100, start + 700, adc=2),
        _row("b1", 200, start + 720, adc=3),
    ]
    assert boot_offsets(rows) == {"b1": start + 500}
    series = device_series(rows, start)
    assert series["gsr"]["t"] == [500, 600, 700]
    assert series["gsr"]["adc"] == [1, 2, 3]


def test_timeline_handles_reboot_with_separate_offsets():
    start = 0
    rows = [
        _row("b1", 5000, 5000, adc=1),
        _row("b2", 0, 6000, adc=2),  # device_ms restarted, but later in session time
    ]
    series = device_series(rows, start)
    assert series["gsr"]["t"] == [5000, 6000]
    assert series["boots"] == 2


def test_timeline_decimates_to_max_points():
    rows = [_row("b", i, i, "ppg", ir=i) for i in range(1000)]
    series = device_series(rows, 0, max_points=100)
    assert len(series["ppg"]["t"]) == 100
    assert series["ppg"]["t"] == sorted(series["ppg"]["t"])
