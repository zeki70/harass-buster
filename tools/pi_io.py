"""LEDs and the person's own sign inputs on the Pi. UNVERIFIED on real hardware.

A new input (gesture sensor, accelerometer) only needs a class with `source` and `poll`, added to
the list in pi_node.open_sign_inputs. The server needs no change: `source` is free text to it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

LED_COUNT = 3
LED_TIMEOUT_MS = 3000
BUTTON_DEBOUNCE_MS = 40
GPIO_PIN_MIN = 0
GPIO_PIN_MAX = 27
I2C_PINS = (2, 3)  # already carrying the sensors


class Switch(Protocol):
    def on(self) -> None: ...
    def off(self) -> None: ...


class SignInput(Protocol):
    """Something the person does on purpose. poll runs every 20 ms, so it must not block."""

    source: str

    def poll(self, now_ms: int) -> bool:
        """True exactly once per sign."""
        ...


class LedPanel:
    """Shows the count from the server. Goes dark by itself so a stale count never stays lit."""

    def __init__(self, leds: Sequence[Switch], timeout_ms: int = LED_TIMEOUT_MS) -> None:
        self._leds = tuple(leds)
        self._timeout_ms = timeout_ms
        self._last_count_ms: int | None = None

    def apply_reply(self, reply: dict, now_ms: int) -> None:
        count = reply.get("led")
        if reply.get("ok") is not True or type(count) is not int or not 0 <= count <= LED_COUNT:
            return
        for index, led in enumerate(self._leds):
            if index < count:
                led.on()
            else:
                led.off()
        self._last_count_ms = now_ms

    def tick(self, now_ms: int) -> None:
        if self._last_count_ms is not None and now_ms - self._last_count_ms > self._timeout_ms:
            self.off()

    def off(self) -> None:
        for led in self._leds:
            led.off()
        self._last_count_ms = None


class ButtonWatcher:
    """Reports a press once the contact has stayed closed for the debounce time."""

    def __init__(self, debounce_ms: int = BUTTON_DEBOUNCE_MS) -> None:
        self._debounce_ms = debounce_ms
        self._raw = False
        self._since_ms = 0
        self._pressed = False

    def poll(self, closed: bool, now_ms: int) -> bool:
        if closed != self._raw:
            self._raw = closed
            self._since_ms = now_ms
        if now_ms - self._since_ms < self._debounce_ms or closed == self._pressed:
            return False
        self._pressed = closed
        return closed


class GpioButton:
    source = "button"

    def __init__(self, read_closed: Callable[[], bool], debounce_ms: int = BUTTON_DEBOUNCE_MS) -> None:
        self._read_closed = read_closed
        self._watcher = ButtonWatcher(debounce_ms)

    def poll(self, now_ms: int) -> bool:
        return self._watcher.poll(self._read_closed(), now_ms)


def validate_pin(pin: int) -> int:
    """BCM numbering. Raises ValueError for pins this device cannot use."""
    if not GPIO_PIN_MIN <= pin <= GPIO_PIN_MAX:
        raise ValueError(f"GPIO {pin} does not exist")
    if pin in I2C_PINS:
        raise ValueError(f"GPIO {pin} is used by I2C")
    return pin


def parse_led_pins(text: str) -> tuple[int, ...]:
    pins = tuple(validate_pin(int(part)) for part in text.split(","))
    if len(pins) != LED_COUNT or len(set(pins)) != LED_COUNT:
        raise ValueError(f"need {LED_COUNT} different pins")
    return pins


def open_gpio_leds(pins: Sequence[int]) -> list[Switch]:
    # Imported here because it exists only on the Pi; this module must load on the development PC.
    from gpiozero import LED

    return [LED(pin) for pin in pins]


def open_gpio_button(pin: int) -> GpioButton:
    """The switch connects the pin to GND, using the Pi's internal pull-up."""
    from gpiozero import Button

    button = Button(pin, pull_up=True)
    return GpioButton(lambda: button.is_pressed)
