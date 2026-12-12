import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from homepod_bridge import LiveSource, load_credentials, wav_header  # noqa: E402


def test_wav_header_is_44_bytes_and_stereo_16bit():
    h = wav_header(44100, 2)
    assert len(h) == 44
    assert h[:4] == b"RIFF" and h[8:12] == b"WAVE"
    channels, rate = struct.unpack_from("<HI", h, 22)
    bits = struct.unpack_from("<H", h, 34)[0]
    assert (channels, rate, bits) == (2, 44100, 16)


def test_live_source_fifo_order():
    src = LiveSource(maxsize=5)
    for i in range(3):
        src.push(bytes([i]))
    assert [src.pop(0.1) for _ in range(3)] == [b"\x00", b"\x01", b"\x02"]


def test_live_source_drops_oldest_when_full():
    src = LiveSource(maxsize=2)
    for i in range(4):
        src.push(bytes([i]))
    assert src.pop(0.1) == b"\x02"
    assert src.pop(0.1) == b"\x03"
    assert src.pop(0.05) is None


def test_credentials_are_optional(tmp_path):
    path = tmp_path / "credentials.json"
    assert load_credentials("Sala", path) is None
    path.write_text('{"name": "Sala", "credentials": "abc"}', encoding="utf-8")
    assert load_credentials("sala", path) == "abc"
    assert load_credentials("Cocina", path) is None


def test_live_audio_source_resamples_and_never_returns_empty():
    import asyncio
    import math
    import array
    from homepod_bridge import make_live_audio_source

    src = LiveSource(maxsize=1000)
    info = {"rate": 48000, "channels": 2}
    cls0 = make_live_audio_source(src, info)
    live = cls0(44100, 2, 2)
    asyncio.run(live.readframes(352))  # primera lectura: descarta lo acumulado al conectar
    tone = array.array("h")
    for i in range(48000):  # 1 s a 48 kHz
        v = int(8000 * math.sin(2 * math.pi * 440 * i / 48000))
        tone.extend((v, v))
    data = tone.tobytes()
    for i in range(0, len(data), 4096):
        src.push(data[i:i + 4096])

    async def read_all():
        out = b""
        for _ in range(int(44100 / 352)):  # ~1 s de paquetes RAOP
            chunk = await live.readframes(352)
            assert len(chunk) == 352 * 4
            out += chunk
        return out

    out = asyncio.run(read_all())
    samples = array.array("h", out)
    samples.byteswap()  # pyatv entrega big-endian
    assert max(samples) > 7000  # llegó el tono, no solo silencio
    # Sin audio en cola: silencio del tamaño pedido, nunca vacío
    asyncio.run(live.readframes(352))  # resto de audio que quedaba
    assert asyncio.run(live.readframes(352)) == b"\x00" * (352 * 4)


def test_open_source_patch_point_exists():
    import pyatv.protocols.raop as raop
    assert callable(raop.open_source)


def test_live_audio_matches_pyatv_byte_order():
    import asyncio
    from homepod_bridge import make_live_audio_source
    from pyatv.protocols.raop.audio_source import _to_audio_samples

    src = LiveSource()
    pcm = bytes([1, 2, 3, 4]) * 352
    live = make_live_audio_source(src, {"rate": 44100, "channels": 2})(44100, 2, 2)
    asyncio.run(live.readframes(352))
    src.push(pcm)
    assert asyncio.run(live.readframes(352)) == _to_audio_samples(pcm)


def test_live_audio_drops_backlog_to_keep_latency_low():
    import asyncio
    from homepod_bridge import make_live_audio_source

    src = LiveSource(maxsize=1000)
    live = make_live_audio_source(src, {"rate": 44100, "channels": 2})(44100, 2, 2)
    asyncio.run(live.readframes(352))
    for _ in range(200):  # ~4.6 s de audio atrasado
        src.push(b"\x01\x00" * 2048)
    asyncio.run(live.readframes(352))
    assert src.pop(timeout=0) is None  # nada esperando en la cola
    assert len(live._buf) <= live._max  # se quedó solo con ~150 ms


def test_set_airplay_latency_overrides_and_restores():
    from pyatv.protocols.raop.protocols import StreamContext
    import homepod_bridge as hb

    restore = hb.set_airplay_latency(500)
    try:
        ctx = StreamContext()
        ctx.reset()
        assert ctx.latency == 22050  # 500 ms a 44.1 kHz
    finally:
        restore()
    ctx = StreamContext()
    ctx.reset()
    assert ctx.latency == 22050 + 44100  # valor original de pyatv
