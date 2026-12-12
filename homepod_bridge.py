"""
HomePod Audio Bridge (prototipo)

Captura el audio del sistema de Windows (WASAPI loopback) y lo envía a un
HomePod por AirPlay sobre Wi-Fi, usando pyatv.

Flujo:
  1. Captura PCM del audio de salida del sistema (PyAudioWPatch).
  2. Lo expone en un servidor HTTP local como stream WAV infinito.
  3. pyatv transmite ese stream al HomePod por AirPlay.

Uso:
  python homepod_bridge.py scan
  python homepod_bridge.py run   --name "Sala"     # transmite el audio
  python homepod_bridge.py pair  --name "Sala"     # opcional: solo si el equipo pide PIN

Estado: prototipo sin probar contra hardware real. Ver README.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import queue
import signal
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pyatv
from pyatv.const import Protocol

CREDS_FILE = Path(__file__).with_name("credentials.json")
DEFAULT_PORT = 8765
CHUNK_FRAMES = 1024          # ~23 ms a 44.1 kHz; latencia baja
MAX_QUEUED_CHUNKS = 40       # tope de buffer (~1 s); si se llena se descartan los más viejos


# ---------------------------------------------------------------------------
# 1. Captura de audio del sistema (Windows, WASAPI loopback)
# ---------------------------------------------------------------------------

class LiveSource:
    """Cola acotada de chunks PCM. Descarta lo viejo si el consumidor se atrasa."""

    def __init__(self, maxsize: int = MAX_QUEUED_CHUNKS):
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=maxsize)

    def push(self, data: bytes) -> None:
        try:
            self._q.put_nowait(data)
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            self._q.put_nowait(data)

    def pop(self, timeout: float = 1.0) -> bytes | None:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None


def capture_loop(source: LiveSource, stop: threading.Event, info: dict) -> None:
    """Lee el audio de salida del sistema y lo empuja a la cola."""
    import pyaudiowpatch as pyaudio  # import local: solo existe en Windows

    p = pyaudio.PyAudio()
    try:
        dev = p.get_default_wasapi_loopback()
        rate = int(dev["defaultSampleRate"])
        channels = int(dev["maxInputChannels"])
        info.update(rate=rate, channels=channels, name=dev["name"])

        stream = p.open(
            format=pyaudio.paInt16,
            channels=channels,
            rate=rate,
            input=True,
            input_device_index=dev["index"],
            frames_per_buffer=CHUNK_FRAMES,
        )
        print(f"[captura] {dev['name']} | {rate} Hz | {channels} canales")
        try:
            while not stop.is_set():
                data = stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                source.push(data)
        finally:
            stream.stop_stream()
            stream.close()
    finally:
        p.terminate()


# ---------------------------------------------------------------------------
# 1b. Fuente de audio en vivo para pyatv (sin HTTP ni archivos)
# ---------------------------------------------------------------------------

try:
    import audioop  # Python <= 3.12: remuestreo en C
except ImportError:  # pragma: no cover - Python 3.13+
    audioop = None


def to_stereo16(data: bytes, channels: int) -> bytes:
    """PCM int16 de N canales -> estéreo int16."""
    if channels == 2:
        return data
    import array
    a = array.array("h", data)
    if channels == 1:
        out = array.array("h", (v for v in a for _ in (0, 1)))
    else:  # más de 2 canales: conservar los dos primeros
        out = array.array("h")
        for i in range(0, len(a) - channels + 1, channels):
            out.append(a[i]); out.append(a[i + 1])
    return out.tobytes()


class Resampler:
    """Convierte PCM estéreo int16 de `in_rate` a `out_rate`."""

    def __init__(self, in_rate: int, out_rate: int):
        self.in_rate, self.out_rate = in_rate, out_rate
        self._state = None
        self._pos = 0.0
        self._last = (0, 0)

    def convert(self, data: bytes) -> bytes:
        if self.in_rate == self.out_rate or not data:
            return data
        if audioop is not None:
            out, self._state = audioop.ratecv(data, 2, 2, self.in_rate, self.out_rate, self._state)
            return out
        import array  # respaldo en Python puro (interpolación lineal)
        a = array.array("h", data)
        n = len(a) // 2
        step = self.in_rate / self.out_rate
        out = array.array("h")
        pos = self._pos
        prev_l, prev_r = self._last
        while pos < n:
            i = int(pos); f = pos - i
            l0, r0 = (prev_l, prev_r) if i == 0 else (a[2 * i - 2], a[2 * i - 1])
            l1, r1 = a[2 * i], a[2 * i + 1]
            out.append(int(l0 + (l1 - l0) * f)); out.append(int(r0 + (r1 - r0) * f))
            pos += step
        self._pos = pos - n
        self._last = (a[-2], a[-1])
        return out.tobytes()


def make_live_audio_source(source: LiveSource, info: dict):
    """AudioSource de pyatv que lee de la captura en vivo.

    Nunca devuelve vacío: si falta audio entrega silencio, porque pyatv
    interpreta "sin datos" como fin de la canción y corta la transmisión.
    """
    from pyatv.interface import MediaMetadata
    from pyatv.protocols.raop.audio_source import AudioSource, _to_audio_samples

    class LiveAudioSource(AudioSource):
        def __init__(self, sample_rate: int, channels: int, sample_size: int):
            self._rate, self._channels, self._size = sample_rate, channels, sample_size
            self._resampler = Resampler(info["rate"], sample_rate)
            self._buf = bytearray()
            # Tope de ~150 ms: si se junta más audio, se tira lo viejo para no
            # sumar retraso al buffer que AirPlay ya tiene (~1.5 s).
            self._max = int(sample_rate * 4 * 0.15)
            self._started = False

        async def readframes(self, nframes: int) -> bytes:
            need = nframes * self._channels * self._size
            if not self._started:
                # Al conectar se juntó audio de varios segundos: descartarlo
                # para empezar con lo que suena ahora.
                while source.pop(timeout=0) is not None:
                    pass
                self._started = True
            while True:  # vaciar todo lo que haya en la cola de captura
                chunk = source.pop(timeout=0)
                if chunk is None:
                    break
                self._buf += self._resampler.convert(to_stereo16(chunk, info["channels"]))
            if len(self._buf) > self._max + need:  # vamos atrás: tirar lo viejo
                del self._buf[: len(self._buf) - need - self._max // 2]
            out = bytes(self._buf[:need])
            del self._buf[:need]
            out += b"\x00" * (need - len(out))
            # pyatv cambia el orden de bytes antes de enviar; sin esto se oye estática
            return _to_audio_samples(out)

        async def get_metadata(self) -> MediaMetadata:
            return MediaMetadata(title="Audio de la PC", artist="WinAirplay")

        @property
        def sample_rate(self) -> int:
            return self._rate

        @property
        def channels(self) -> int:
            return self._channels

        @property
        def sample_size(self) -> int:
            return self._size

        @property
        def duration(self) -> int:
            return 0

    return LiveAudioSource


# ---------------------------------------------------------------------------
# 2. Servidor HTTP local que entrega un WAV "infinito"
# ---------------------------------------------------------------------------

def wav_header(rate: int, channels: int, bits: int = 16) -> bytes:
    """Cabecera WAV con tamaños 0xFFFFFFFF (stream sin fin)."""
    byte_rate = rate * channels * bits // 8
    block_align = channels * bits // 8
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 0xFFFFFFFF, b"WAVE",
        b"fmt ", 16, 1, channels, rate, byte_rate, block_align, bits,
        b"data", 0xFFFFFFFF,
    )


def make_handler(source: LiveSource, info: dict):
    class StreamHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self):  # noqa: N802 (nombre requerido por http.server)
            if self.path.rstrip("/") not in ("/stream.wav", ""):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(wav_header(info["rate"], info["channels"]))
                while True:
                    chunk = source.pop()
                    if chunk is not None:
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # pyatv cerró la conexión (fin de transmisión)

        def log_message(self, *args):  # silenciar logs HTTP
            return

    return StreamHandler


def start_http_server(source: LiveSource, info: dict, port: int) -> HTTPServer:
    server = HTTPServer(("127.0.0.1", port), make_handler(source, info))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------------------
# 3. AirPlay con pyatv
# ---------------------------------------------------------------------------

async def find_device(name: str, protocol=None):
    loop = asyncio.get_running_loop()
    devices = await pyatv.scan(loop, timeout=5, protocol=protocol)
    for dev in devices:
        if dev.name.lower() == name.lower():
            return dev
    names = ", ".join(d.name for d in devices) or "(ninguno)"
    raise SystemExit(f"No encontré '{name}'. Dispositivos vistos: {names}")


async def cmd_scan() -> None:
    loop = asyncio.get_running_loop()
    for dev in await pyatv.scan(loop, timeout=5):
        print(f"- {dev.name}  ({dev.address})")


async def cmd_pair(name: str) -> None:
    loop = asyncio.get_running_loop()
    dev = await find_device(name)
    pairing = await pyatv.pair(dev, Protocol.AirPlay, loop)
    await pairing.begin()
    pairing.pin(input("PIN que muestra el dispositivo: ").strip())
    await pairing.finish()
    if not pairing.has_paired:
        raise SystemExit("El emparejamiento no se completó.")
    creds = {"name": dev.name, "credentials": pairing.service.credentials}
    await pairing.close()
    CREDS_FILE.write_text(json.dumps(creds, indent=2), encoding="utf-8")
    print(f"Emparejado con '{dev.name}'. Credenciales en {CREDS_FILE.name}")


def load_credentials(name: str, path: Path = CREDS_FILE) -> str | None:
    """Credenciales guardadas para `name`, o None si no hay.

    El HomePod no tiene pantalla y casi siempre acepta AirPlay sin PIN,
    así que emparejar es opcional.
    """
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if str(data.get("name", "")).lower() != name.lower():
        return None
    return data.get("credentials")


DEFAULT_LATENCY_MS = 500     # pyatv usa 1500 por defecto
MIN_LATENCY_MS = 250         # mínimo que pyatv anuncia al HomePod (11025 muestras)


def set_airplay_latency(ms: int):
    """Cambia el retardo que pyatv le declara al HomePod (por defecto 1.5 s).

    pyatv lo fija en StreamContext.reset() justo antes de transmitir, así que
    se envuelve ese método. Devuelve una función que deshace el cambio.
    """
    from pyatv.protocols.raop.protocols import StreamContext

    original = StreamContext.reset

    def reset(self):
        original(self)
        self.latency = int(self.sample_rate * ms / 1000)

    StreamContext.reset = reset

    def restore():
        StreamContext.reset = original

    return restore


async def stream_to_homepod(name: str, source: LiveSource, info: dict,
                            latency_ms: int = DEFAULT_LATENCY_MS) -> None:
    import pyatv.protocols.raop as raop
    from pyatv.interface import MediaMetadata

    loop = asyncio.get_running_loop()
    # Solo RAOP (audio). Con el servicio AirPlay completo, pyatv intenta abrir
    # un canal de control remoto que el HomePod rechaza si no hay emparejamiento.
    dev = await find_device(name, protocol=Protocol.RAOP)
    creds = load_credentials(dev.name)
    if creds:
        dev.set_credentials(Protocol.RAOP, creds)

    # pyatv no sabe leer un stream en vivo sin fin (bloquea buscando el final),
    # así que le damos nuestra propia fuente de audio.
    live_cls = make_live_audio_source(source, info)
    original_open = raop.open_source

    async def open_live(_file, sample_rate, channels, sample_size):
        return live_cls(sample_rate, channels, sample_size)

    raop.open_source = open_live
    restore_latency = set_airplay_latency(latency_ms)
    atv = await pyatv.connect(dev, loop)
    try:
        print(f"[airplay] transmitiendo a '{name}' con retardo de {latency_ms} ms. Ctrl+C para detener.")
        await atv.stream.stream_file("live", metadata=MediaMetadata(title="Audio de la PC"))
    finally:
        raop.open_source = original_open
        restore_latency()
        atv.close()


async def cmd_run(name: str, port: int, latency_ms: int = DEFAULT_LATENCY_MS) -> None:
    source = LiveSource()
    info: dict = {}
    stop = threading.Event()

    capture = threading.Thread(target=capture_loop, args=(source, stop, info), daemon=True)
    capture.start()
    # Esperar a que la captura reporte formato de audio
    for _ in range(100):
        if "rate" in info:
            break
        await asyncio.sleep(0.05)
    else:
        raise SystemExit("No se pudo iniciar la captura de audio.")

    try:
        await stream_to_homepod(name, source, info, latency_ms)
    finally:
        stop.set()


def main() -> None:
    parser = argparse.ArgumentParser(description="Audio de Windows al HomePod por AirPlay")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan", help="Listar HomePods/AirPlay en la red")

    p_pair = sub.add_parser("pair", help="Emparejar (opcional; solo si el equipo pide PIN)")
    p_pair.add_argument("--name", required=True)

    p_run = sub.add_parser("run", help="Transmitir el audio del sistema")
    p_run.add_argument("--name", required=True)
    p_run.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_run.add_argument(
        "--latency-ms", type=int, default=DEFAULT_LATENCY_MS,
        help=f"Retardo de AirPlay en ms (por defecto {DEFAULT_LATENCY_MS}; "
             f"mínimo anunciado {MIN_LATENCY_MS}; 1500 = valor original de pyatv)",
    )

    args = parser.parse_args()
    if args.cmd == "scan":
        asyncio.run(cmd_scan())
    elif args.cmd == "pair":
        asyncio.run(cmd_pair(args.name))
    elif args.cmd == "run":
        try:
            if args.latency_ms < MIN_LATENCY_MS:
                print(f"Aviso: {args.latency_ms} ms está por debajo del mínimo anunciado "
                      f"({MIN_LATENCY_MS} ms); el HomePod puede cortar o ignorarlo.")
            asyncio.run(cmd_run(args.name, args.port, args.latency_ms))
        except KeyboardInterrupt:
            print("\nDetenido.")


if __name__ == "__main__":
    sys.exit(main())
