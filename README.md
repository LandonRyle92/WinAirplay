# HomePod Audio Bridge

Envía el audio de tu PC con Windows a un HomePod por AirPlay sobre Wi-Fi, sin anuncios ni licencias.

> **Estado: prototipo.** El código no se ha probado contra un HomePod real. La captura de audio y la conexión AirPlay con `pyatv` son las partes a validar.

## Cómo funciona

1. **Captura** el audio de salida del sistema con WASAPI loopback (PyAudioWPatch).
2. **Expone** ese audio en `http://127.0.0.1:8765/stream.wav` como WAV sin fin.
3. **Transmite** ese stream al HomePod con [pyatv](https://github.com/postlund/pyatv), que maneja AirPlay.

Bluetooth no sirve: el HomePod no acepta audio por Bluetooth. La vía es AirPlay por Wi-Fi.

Latencia esperada: 1 a 2 segundos. AirPlay tiene un buffer inherente. Es adecuado para música, pero no para video sin compensar el desfase.

## Requisitos

- Windows 10 u 11
- Python 3.10 o superior
- **ffmpeg** en el PATH (pyatv lo usa para codificar). Descarga: https://ffmpeg.org/download.html
- PC y HomePod en la misma red Wi-Fi

## Instalación

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Uso

```powershell
# 1. Ver los HomePods en la red
python homepod_bridge.py scan

# 2. Emparejar (una sola vez). Pedirá el PIN que muestra el HomePod.
python homepod_bridge.py pair --name "Nombre de tu HomePod"

# 3. Transmitir el audio del sistema
python homepod_bridge.py run --name "Nombre de tu HomePod"
```

Ctrl+C detiene la transmisión.

## Archivos

- `homepod_bridge.py`: el programa completo.
- `requirements.txt`: dependencias.
- `credentials.json`: se genera al emparejar. **No lo subas a git** (ya está en `.gitignore`).

## Pendiente de validar

- Que `stream_file` de pyatv acepte un stream HTTP en vivo sin fin. Si la versión instalada no lo permite, la función `stream_to_homepod` es el único punto a ajustar.
- Latencia real con tu red y tu modelo de HomePod.
- Compatibilidad del loopback según la tarjeta de sonido.

## Aviso

Es un proyecto personal para uso propio. Usa pyatv, una librería de código abierto. No está afiliado a Apple.
