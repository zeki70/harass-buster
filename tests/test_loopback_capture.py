"""PC-output recording: down-mix and resampling (the WASAPI part needs real hardware)."""

import numpy as np

from server.loopback_capture import Resampler, to_int16_bytes, to_mono


def tone(freq, rate, seconds):
    return 8000 * np.sin(2 * np.pi * freq * np.arange(int(rate * seconds)) / rate)


def dominant(x, rate):
    spec = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    return np.fft.rfftfreq(x.size, 1 / rate)[spec.argmax()]


def run_in_chunks(r, x, size):
    return np.concatenate([r.process(x[i : i + size]) for i in range(0, x.size, size)])


def test_48k_to_16k_keeps_pitch_and_length_across_chunks():
    x = tone(440, 48_000, 2.0)
    out = run_in_chunks(Resampler(48_000), x, 1024)
    assert abs(out.size - 32_000) <= 2
    assert abs(dominant(out, 16_000) - 440) < 2
    assert abs(np.abs(out[2000:-2000]).max() - 8000) < 300  # no level change, no clicks at chunk borders


def test_44_1k_is_also_supported():
    out = run_in_chunks(Resampler(44_100), tone(1000, 44_100, 1.0), 1000)
    assert abs(out.size - 16_000) <= 2
    assert abs(dominant(out, 16_000) - 1000) < 3


def test_sounds_above_8k_are_filtered_out():
    out = run_in_chunks(Resampler(48_000), tone(12_000, 48_000, 1.0), 1024)
    assert np.abs(out[500:-500]).max() < 400  # would alias to 4 kHz without the low-pass


def test_stereo_is_mixed_down():
    stereo = np.array([[1000, 3000], [-1000, -3000]], dtype=np.int16).tobytes()
    assert to_mono(stereo, 2).tolist() == [2000.0, -2000.0]


def test_int16_conversion_clips():
    assert np.frombuffer(to_int16_bytes(np.array([40000.0, -40000.0, 1.4])), dtype=np.int16).tolist() == [
        32767, -32768, 1]
