"""Pi LEDs, button and reply handling with fakes. Real GPIO is not covered here."""

import asyncio
import json

import pytest
import websockets

from tools import ws_sender
from tools.pi_io import (
    ButtonWatcher,
    GpioButton,
    LedPanel,
    parse_led_pins,
    validate_pin,
)
from tools.pi_node import SensorNode, poll_sign_inputs
from tools.ws_sender import EnvelopeSender


class FakeLed:
    def __init__(self):
        self.lit = False

    def on(self):
        self.lit = True

    def off(self):
        self.lit = False


def panel(timeout_ms=3000):
    leds = [FakeLed() for _ in range(3)]
    return LedPanel(leds, timeout_ms), leds


def lit(leds):
    return [led.lit for led in leds]


# ---- LEDs ------------------------------------------------------------------
def test_reply_lights_that_many_leds_from_the_first():
    p, leds = panel()
    p.apply_reply({"ok": True, "n": 1, "led": 2}, 0)
    assert lit(leds) == [True, True, False]
    p.apply_reply({"ok": True, "n": 1, "led": 1}, 100)
    assert lit(leds) == [True, False, False]


def test_rejected_reply_changes_nothing():
    p, leds = panel()
    p.apply_reply({"ok": True, "n": 1, "led": 3}, 0)
    p.apply_reply({"ok": False, "error": "bad"}, 100)
    assert lit(leds) == [True, True, True]


@pytest.mark.parametrize("value", [-1, 4, "2", 1.5, True, None])
def test_invalid_led_value_is_ignored(value):
    p, leds = panel()
    p.apply_reply({"ok": True, "n": 1, "led": 1}, 0)
    p.apply_reply({"ok": True, "n": 1, "led": value}, 100)
    assert lit(leds) == [True, False, False]


def test_leds_go_dark_when_replies_stop():
    p, leds = panel(timeout_ms=3000)
    p.apply_reply({"ok": True, "n": 1, "led": 3}, 1000)
    p.tick(3999)
    assert lit(leds) == [True, True, True]
    p.tick(4001)
    assert lit(leds) == [False, False, False]


def test_a_rejected_reply_does_not_keep_old_leds_alive():
    p, leds = panel(timeout_ms=3000)
    p.apply_reply({"ok": True, "n": 1, "led": 2}, 0)
    p.apply_reply({"ok": False, "error": "bad"}, 2900)
    p.tick(3100)
    assert lit(leds) == [False, False, False]


def test_off_clears_every_led():
    p, leds = panel()
    p.apply_reply({"ok": True, "n": 1, "led": 3}, 0)
    p.off()
    assert lit(leds) == [False, False, False]


def test_panel_without_leds_does_nothing():
    p = LedPanel([])
    p.apply_reply({"ok": True, "n": 1, "led": 2}, 0)
    p.tick(10_000)
    p.off()


# ---- button ----------------------------------------------------------------
def test_held_button_counts_once_after_it_settles():
    watcher = ButtonWatcher(debounce_ms=40)
    assert [watcher.poll(True, t) for t in (0, 20, 40, 60, 80)] == [False, False, True, False, False]


def test_contact_bounce_is_not_a_press():
    watcher = ButtonWatcher(debounce_ms=40)
    assert not any(watcher.poll(v, t) for v, t in [(True, 0), (False, 20), (True, 40), (False, 60)])


def test_button_must_be_released_before_the_next_press():
    watcher = ButtonWatcher(debounce_ms=40)
    samples = [(True, 0), (True, 40), (False, 60), (False, 100), (True, 120), (True, 160)]
    assert [watcher.poll(v, t) for v, t in samples] == [False, True, False, False, False, True]


class FakeInput:
    source = "gesture"

    def __init__(self, results):
        self.results = iter(results)

    def poll(self, now_ms):
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def node_with_records():
    records = []
    return SensorNode(_no_sensor, _no_sensor, 3.3, records.append), records


def test_gpio_button_is_a_sign_input():
    closed = iter([True, True, True])
    button = GpioButton(lambda: next(closed), debounce_ms=40)
    assert button.source == "button"
    assert [button.poll(t) for t in (0, 20, 40)] == [False, False, True]


def test_any_input_sends_a_sign_on_the_shared_sequence():
    node, records = node_with_records()
    poll_sign_inputs(node, [FakeInput([False, True])], 480)
    poll_sign_inputs(node, [FakeInput([True])], 500)
    assert records[-1] == {"type": "sign", "seq": 1, "device_ms": 500, "source": "gesture"}


def test_a_broken_input_is_reported_and_the_others_keep_working():
    node, records = node_with_records()
    healthy = FakeInput([True])
    healthy.source = "accel"
    poll_sign_inputs(node, [FakeInput([RuntimeError("gpio")]), healthy], 500)
    assert [r["type"] for r in records] == ["hello", "status", "sign"]
    assert records[1]["code"] == "sign_input_error"
    assert records[2]["source"] == "accel"


def _no_sensor():
    raise OSError("absent")


# ---- pins ------------------------------------------------------------------
def test_led_pins_need_three_different_numbers():
    assert parse_led_pins("17,27,22") == (17, 27, 22)
    for text in ("17,27", "17,17,22", "17,27,x", "17,27,22,23"):
        with pytest.raises(ValueError):
            parse_led_pins(text)


@pytest.mark.parametrize("pin", [2, 3, -1, 28])
def test_i2c_and_out_of_range_pins_are_refused(pin):
    with pytest.raises(ValueError):
        validate_pin(pin)


# ---- sender ----------------------------------------------------------------
class FakeWs:
    """Replies to each message, then drops the connection after `replies` of them."""

    def __init__(self, replies):
        self.left = replies
        self.sent = []

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def recv(self):
        if self.left == 0:
            raise websockets.ConnectionClosedError(None, None)
        self.left -= 1
        return json.dumps({"ok": True, "n": 0, "led": 2})


@pytest.fixture
def fast_sender(monkeypatch):
    monkeypatch.setattr(ws_sender, "FLUSH_INTERVAL_S", 0.001)
    monkeypatch.setattr(ws_sender, "KEEPALIVE_S", 0.0)


def pump(sender, ws):
    async def run():
        with pytest.raises(websockets.ConnectionClosed):
            await sender._pump(ws)

    asyncio.run(run())


def test_every_reply_reaches_the_callback(fast_sender):
    replies = []
    sender = EnvelopeSender("ws://unused", "A", on_reply=replies.append)
    sender.push("A-1", {"type": "hello", "seq": 0, "device_ms": 0})
    pump(sender, FakeWs(1))
    assert replies == [{"ok": True, "n": 0, "led": 2}]


def test_quiet_device_sends_empty_messages_to_keep_getting_replies(fast_sender):
    sender = EnvelopeSender("ws://unused", "A")
    sender.push("A-1", {"type": "hello", "seq": 0, "device_ms": 0})
    ws = FakeWs(3)
    pump(sender, ws)
    assert ws.sent[0]["records"] == [{"type": "hello", "seq": 0, "device_ms": 0}]
    assert ws.sent[1]["records"] == []
    assert ws.sent[1]["boot_id"] == "A-1"
    assert ws.sent[1]["v"] == 2


def test_a_failing_callback_does_not_stop_the_sender(fast_sender):
    def broken(_reply):
        raise RuntimeError("gpio")

    sender = EnvelopeSender("ws://unused", "A", on_reply=broken)
    sender.push("A-1", {"type": "hello", "seq": 0, "device_ms": 0})
    ws = FakeWs(2)
    pump(sender, ws)
    assert len(ws.sent) == 3


@pytest.mark.parametrize("text", ["not json", "[1]"])
def test_a_garbled_reply_keeps_the_batch_for_the_next_connection(fast_sender, text):
    class GarbledWs(FakeWs):
        async def recv(self):
            return text

    sender = EnvelopeSender("ws://unused", "A")
    sender.push("A-1", {"type": "hello", "seq": 0, "device_ms": 0})

    async def run():
        with pytest.raises(ValueError):
            await sender._pump(GarbledWs(1))

    asyncio.run(run())
    assert sender._take_batch() == ("A-1", [{"type": "hello", "seq": 0, "device_ms": 0}])


def test_nothing_is_sent_before_the_first_record(fast_sender):
    sender = EnvelopeSender("ws://unused", "A")
    ws = FakeWs(0)

    async def run():
        task = asyncio.create_task(sender._pump(ws))
        await asyncio.sleep(0.02)
        task.cancel()

    asyncio.run(run())
    assert ws.sent == []


def test_losing_the_connection_is_reported(monkeypatch):
    lost = []
    sender = EnvelopeSender("ws://127.0.0.1:9", "A", on_lost=lambda: lost.append(True))

    async def run():
        task = asyncio.create_task(sender.run())
        while not lost:
            await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(asyncio.wait_for(run(), 10))
    assert lost
