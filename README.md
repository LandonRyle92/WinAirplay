# HomePod Audio Bridge

Envía el audio de tu PC con Windows a un HomePod por AirPlay sobre Wi-Fi, sin anuncios ni licencias.

> **Estado: prototipo.** El código no se ha probado contra un HomePod real. La captura de audio y la conexión AirPlay con `pyatv` son las partes a validar.

## Cómo funciona

1. **Captura** el audio de salida del sistema con WASAPI loopback (PyAudioWPatch).
2. **Expone** ese audio en `http://127.0.0.1:8765/stream.wav` como WAV sin fin.
3. **Transmite** ese stream al HomePod con [pyatv](https://github.com/postlund/pyatv), que maneja AirPlay.

Bluetooth no sirve: el HomePod no acepta audio por Bluetooth. La vía es AirPlay por Wi-Fi.

Latencia esperada: 1 a 2 segundos. AirPlay tiene un buffer inherente. Es adecuado para música, pero no para video sin compensar el desfase.

## Alcance

Pensado para **música y pistas de fondo** en el HomePod. No sirve para:

- **Películas:** el audio llega al HomePod con 1 a 2 s de retardo, y la imagen sale en la pantalla al instante. Usa el audio de la laptop para video.
- **Batería electrónica o instrumentos en vivo:** el retardo impide tocar. Monitorea directo desde el módulo, unos audífonos o una interfaz USB.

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

# 2. Transmitir el audio del sistema
python homepod_bridge.py run --name "Nombre de tu HomePod"

# Opcional: emparejar solo si el equipo pide un PIN (el HomePod casi nunca lo pide)
python homepod_bridge.py pair --name "Nombre de tu HomePod"
```

Ctrl+C detiene la transmisión.

## Archivos

- `homepod_bridge.py`: el programa completo.
- `requirements.txt`: dependencias.
- `credentials.json`: se genera solo si emparejas (opcional). **No lo subas a git** (ya está en `.gitignore`).

## Pruebas

```powershell
pip install pytest
pytest
```

Las pruebas cubren la cabecera WAV y la cola de audio. No prueban captura ni AirPlay, que requieren Windows y un HomePod.

## Pendiente de validar

- Que `stream_file` de pyatv acepte un stream HTTP en vivo sin fin. Si la versión instalada no lo permite, la función `stream_to_homepod` es el único punto a ajustar.
- Latencia real con tu red y tu modelo de HomePod.
- Compatibilidad del loopback según la tarjeta de sonido.

## Aviso

Es un proyecto personal para uso propio. Usa pyatv, una librería de código abierto. No está afiliado a Apple.
