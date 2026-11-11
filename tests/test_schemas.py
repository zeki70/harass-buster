import json

import pytest

from server.schemas import LineParseError, parse_envelope, parse_serial_line


def test_serial_gsr_line_parses():
    line = parse_serial_line(b'{"v":1,"type":"gsr","device_id":"A","seq":1,"device_ms":100,"adc":512}\r\n')
    assert line.device_id == "A"
    assert line.record.type == "gsr"
    assert line.record.adc == 512


def test_serial_ppg_red_is_optional():
    line = parse_serial_line('{"v":1,"type":"ppg","device_id":"B","seq":2,"device_ms":120,"ir":84210}')
    assert line.record.ir == 84210
    assert line.record.red is None


@pytest.mark.parametrize("raw", ["", "   ", "# debug: started", b"\n"])
def test_blank_and_comment_lines_are_skipped(raw):
    assert parse_serial_line(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[1,2]",
        '{"v":2,"type":"gsr","device_id":"A","seq":1,"device_ms":1,"adc":1}',
        '{"v":1,"type":"gsr","device_id":"C","seq":1,"device_ms":1,"adc":1}',
        '{"v":1,"type":"temp","device_id":"A","seq":1,"device_ms":1}',
        '{"v":1,"type":"gsr","device_id":"A","seq":-1,"device_ms":1,"adc":1}',
        '{"v":1,"type":"gsr","device_id":"A","seq":1,"device_ms":1,"adc":5000}',
        '{"v":1,"type":"ppg","device_id":"A","seq":1,"device_ms":1}',
        b'{"v":1,"type":"gsr","device_id":"A","seq":1,"device_ms":1,"adc":1,"pad":"' + b"x" * 300 + b'"}',
        b"\xff\xfe",
    ],
)
def test_malformed_lines_raise(raw):
    with pytest.raises(LineParseError):
        parse_serial_line(raw)


def _envelope(**overrides):
    base = {
        "v": 1,
        "device_id": "A",
        "boot_id": "A-1",
        "records": [{"type": "gsr", "seq": 0, "device_ms": 0, "adc": 400}],
    }
    return json.dumps({**base, **overrides})


def test_envelope_parses_mixed_records():
    env = parse_envelope(
        _envelope(
            records=[
                {"type": "hello", "seq": 0, "device_ms": 1, "fw": "0.1"},
                {"type": "ppg", "seq": 1, "device_ms": 20, "ir": 9, "red": 8},
                {"type": "status", "seq": 2, "device_ms": 30, "code": "max30102_not_found"},
            ]
        )
    )
    assert [r.type for r in env.records] == ["hello", "ppg", "status"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"device_id": "Z"},
        {"boot_id": "../etc"},
        {"boot_id": ""},
        {"v": 4},
        {"records": [{"type": "gsr", "seq": 0, "device_ms": 0}]},
        {"records": [{"type": "gsr", "seq": 0, "device_ms": 0, "adc": 1}] * 1001},
    ],
)
def test_bad_envelopes_rejected(overrides):
    with pytest.raises(ValueError):
        parse_envelope(_envelope(**overrides))
