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


async def stream_to_homepod(name: str, url: str, stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    # Solo RAOP (audio). Con el servicio AirPlay completo, pyatv intenta abrir
    # un canal de control remoto que el HomePod rechaza si no hay emparejamiento.
    dev = await find_device(name, protocol=Protocol.RAOP)
    creds = load_credentials(dev.name)
    if creds:
        dev.set_credentials(Protocol.RAOP, creds)

    atv = await pyatv.connect(dev, loop)
    try:
        print(f"[airplay] transmitiendo a '{name}'. Ctrl+C para detener.")
        # stream_file acepta URL: pyatv usa ffmpeg para leerla y codificarla.
        await atv.stream.stream_file(url)
    finally:
        atv.close()


async def cmd_run(name: str, port: int) -> None:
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

    server = start_http_server(source, info, port)
    url = f"http://127.0.0.1:{port}/stream.wav"
    try:
        await stream_to_homepod(name, url, asyncio.Event())
    finally:
        stop.set()
        server.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description="Audio de Windows al HomePod por AirPlay")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan", help="Listar HomePods/AirPlay en la red")

    p_pair = sub.add_parser("pair", help="Emparejar (opcional; solo si el equipo pide PIN)")
    p_pair.add_argument("--name", required=True)

    p_run = sub.add_parser("run", help="Transmitir el audio del sistema")
    p_run.add_argument("--name", required=True)
    p_run.add_argument("--port", type=int, default=DEFAULT_PORT)

    args = parser.parse_args()
    if args.cmd == "scan":
        asyncio.run(cmd_scan())
    elif args.cmd == "pair":
        asyncio.run(cmd_pair(args.name))
    elif args.cmd == "run":
        try:
            asyncio.run(cmd_run(args.name, args.port))
        except KeyboardInterrupt:
            print("\nDetenido.")


if __name__ == "__main__":
    sys.exit(main())
