import asyncio

from tools.bridge import SerialReader
from tools.ws_sender import EnvelopeSender


class ImmediateLoop:
    def call_soon_threadsafe(self, fn, *args):
        fn(*args)


def make_reader(device="A"):
    sender = EnvelopeSender("ws://unused", device)
    return SerialReader("COMX", device, sender, ImmediateLoop()), sender


def line(seq, ms, device="A", kind="gsr", extra='"adc":500'):
    return f'{{"v":1,"type":"{kind}","device_id":"{device}","seq":{seq},"device_ms":{ms},{extra}}}\n'.encode()


def test_bridge_forwards_records_without_version_or_device():
    reader, sender = make_reader()
    reader.handle_line(line(0, 10))
    boot, batch = sender._take_batch()
    assert boot == reader.boot_id
    assert batch == [{"type": "gsr", "seq": 0, "device_ms": 10, "adc": 500}]


def test_bridge_new_boot_id_when_seq_restarts():
    reader, sender = make_reader()
    reader.handle_line(line(10, 1000))
    first_boot = reader.boot_id
    reader.boot_id = first_boot  # deterministic compare below
    reader._new_boot_id = lambda: "A-second"
    reader.handle_line(line(0, 5))
    assert reader.boot_id == "A-second"
    # records from the two boots never share an envelope
    assert sender._take_batch()[0] == first_boot
    assert sender._take_batch()[0] == "A-second"


def test_bridge_drops_wrong_device_and_garbage():
    reader, sender = make_reader("A")
    reader.handle_line(line(0, 1, device="B"))
    reader.handle_line(b"garbage\n")
    reader.handle_line(b"# debug\n")
    assert sender._take_batch() is None
    assert reader.bad_lines == 1


def test_sender_buffer_is_bounded():
    sender = EnvelopeSender("ws://unused", "A")
    for i in range(sender._buffer.maxlen + 5):
        sender.push("b", {"seq": i})
    assert sender.dropped_while_offline == 5
    assert len(sender._buffer) == sender._buffer.maxlen


def test_sender_delivers_to_real_server(tmp_path):
    """Simulator path: EnvelopeSender -> uvicorn server -> stored JSONL."""
    import socket
    import threading

    import uvicorn

    from server.main import create_app
    from server.transcription import StaticTranscriber

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    app = create_app(data_dir=tmp_path, recorder_factory=None, transcriber=StaticTranscriber([]))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        import httpx

        for _ in range(100):
            try:
                httpx.get(f"http://127.0.0.1:{port}/api/status", timeout=0.2)
                break
            except httpx.HTTPError:
                asyncio.run(asyncio.sleep(0.05))

        async def send():
            sender = EnvelopeSender(f"ws://127.0.0.1:{port}/ws/device/B", "B")
            for i in range(20):
                sender.push("B-1", {"type": "ppg", "seq": i, "device_ms": i * 20, "ir": 100_000})
            task = asyncio.create_task(sender.run())
            for _ in range(50):
                await asyncio.sleep(0.05)
                if not sender._buffer:
                    break
            await asyncio.sleep(0.1)
            task.cancel()

        asyncio.run(send())
        status = httpx.get(f"http://127.0.0.1:{port}/api/status").json()
        assert status["devices"]["B"]["counts"] == {"ppg": 20}
        assert status["devices"]["A"]["counts"] == {}
    finally:
        server.should_exit = True
        thread.join(timeout=5)
