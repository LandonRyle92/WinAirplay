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
