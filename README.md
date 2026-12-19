# MakakinhoFalante 🎙️

Convertí tu celular Android en el micrófono de tu PC con Windows, sin instalar apps de terceros ni drivers dudosos. Vos controlás todo el código: captura, transporte y reproducción.

## ¿Cómo funciona?

```
┌────────────────────────── Android ──────────────────────────┐
│ AudioRecord 48 kHz mono PCM16 (10 ms)                       │
│   ├─ VAD por RMS ──► FLAG_SILENCE (paquete mínimo)          │
│   ├─ Mute UI ──────► FLAG_MUTE (paquete mínimo)             │
│   └─ Opus opcional (MediaCodec, Android 10+)                │
│ UdpSender (bind a misma /24 del tethering) + token opcional │
└──────────────────────────────┬──────────────────────────────┘
                               │ UDP (USB-RNDIS / WiFi)
                               ▼
┌────────────────────────── PC (Python) ──────────────────────┐
│ Socket UDP :5005                                            │
│  decode() ─► SessionTracker (secuencia, jitter EWMA, auth,  │
│              pérdidas, timeout/reconexión)                  │
│  OpusDecoder opcional ─► PCM16                              │
│  JitterBuffer (prebuffer adaptativo + drift drop/insert)    │
│  sounddevice OutputStream callback ─► estéreo               │
└──────────────────────────────┬──────────────────────────────┘
                               ▼
                 VB-Audio Virtual Cable (CABLE Input)
                               ▼
             Discord / Zoom / OBS (micrófono: CABLE Output)

Autodescubrimiento: servidor ── UDP broadcast :5006 ("MFDS"+JSON) ──► app Android
```

1. La app Android captura el micrófono con `AudioRecord` y manda frames de 10 ms por UDP a la PC.
2. El servidor en la PC valida el protocolo, autentica el token opcional, maneja pérdidas/jitter/drift y reproduce el audio hacia `CABLE Input`.
3. VB-Cable expone `CABLE Output` como micrófono virtual para cualquier aplicación.

> **Nota sobre la interfaz virtual:** Windows no permite crear un dispositivo de audio virtual sin un driver de kernel firmado. Por eso usamos [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) (gratuito) como la pieza de "hardware virtual". Todo el resto —captura, transporte, lógica de reproducción, descubrimiento y robustez— es código propio de este proyecto.

## Requisitos

### PC (Windows 10/11)
- Python 3.10+ (el entorno verificado usa 3.14)
- VB-Audio Virtual Cable
- Dependencias Python: `sounddevice`, `numpy`, `pytest` (`server/requirements.txt`)
- Opcional (Opus): `opuslib` + librería nativa `libopus` (`server/requirements-opus.txt`)
- Opcional (empaquetado): `server/requirements-dev.txt` (`pyinstaller`)

### Celular
- Android 8.0+ (API 26); Opus requiere Android 10+ (API 29)
- Android Studio / Gradle para compilar el cliente

### Red
- PC y celular en la misma red local (WiFi o USB tethering/RNDIS)
- Firewall de Windows debe permitir UDP entrante en el puerto de audio (5005 por defecto). El servidor detecta la regla y solicita UAC para crearla, con fallback al comando manual de PowerShell.

## Estructura del proyecto

```
MakakinhoFalante/
├── server/
│   ├── main.py              # Orquestación UDP + audio + discovery + stats
│   ├── config.py            # Constantes de protocolo/audio/red
│   ├── protocol.py          # Cabecera v2, flags, token, Opus, validación
│   ├── session.py           # Secuencia, auth, pérdidas, jitter EWMA, timeout
│   ├── jitter_buffer.py     # Buffer FIFO adaptativo + compensación de drift
│   ├── player.py            # OutputStream callback mono→estéreo
│   ├── devices.py           # Resolución CABLE Input por nombre + host API
│   ├── firewall.py          # Regla UDP entrante (detección/UAC/fallback)
│   ├── discovery.py         # Anuncio broadcast "MFDS"+JSON
│   ├── opus_codec.py        # Decoder Opus opcional
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── requirements-opus.txt
│   ├── tools/send_dummy.py  # Emisor de prueba (soporta --token)
│   └── tests/               # Tests de protocolo, buffer, sesión y carga
├── android-client/
│   └── app/src/main/java/com/makakinho/falante/
│       ├── MainActivity.kt            # UI, VU meter, mute, discovery, prefs
│       ├── audio/AudioConfig.kt       # Constantes espejo del server
│       ├── audio/Protocol.kt          # Cabecera v2 en Kotlin
│       ├── audio/AudioMath.kt         # RMS / nivel dBFS / VAD
│       ├── audio/OpusEncoder.kt       # Opus opcional con MediaCodec
│       ├── net/UdpSender.kt           # Socket UDP + bind a red RNDIS
│       ├── net/DiscoveryClient.kt     # Escucha anuncios broadcast :5006
│       └── service/AudioCaptureService.kt  # Foreground service microphone
├── scripts/build_windows.ps1
├── run_server.py
├── README.md
├── IMPLEMENTATION.md
└── PLAN_DE_ACCION.md
```

## Protocolo UDP v2

Little-endian, un datagrama por frame de audio de **10 ms** (480 muestras a 48 kHz).

### Cabecera

| Offset | Bytes | Campo | Descripción |
|-------:|------:|-------|-------------|
| 0 | 2 | `magic` | `b"MF"` |
| 2 | 1 | `version` | `2` (el servidor acepta también `1`) |
| 3 | 1 | `flags` | bits de control (tabla siguiente) |
| 4 | 4 | `seq` | uint32 incremental con wraparound |
| 8 | 8 | `timestamp_ms` | uint64; reloj monotónico del emisor (`elapsedRealtime`) |
| 16 | 4 | `token` | uint32 opcional; presente solo si `FLAG_TOKEN` |
| 16/20 | N | `payload` | PCM16 mono (960 B), vacío en silencio/mute, o frame Opus |

### Flags

| Bit | Nombre | Significado |
|-----|--------|-------------|
| 0x01 | `FLAG_MUTE` | El micrófono está silenciado; payload puede ser vacío (16 o 20 B). El servidor reproduce silencio. |
| 0x02 | `FLAG_SILENCE` | VAD detectó silencio; payload puede ser vacío para ahorrar ancho de banda. |
| 0x04 | `FLAG_TOKEN` | La cabecera incluye `token` uint32 antes del payload. |
| 0x08 | `FLAG_OPUS` | El payload es un frame Opus de 10 ms mono/48 kHz (longitud variable, máx. 1276 B). |

Reglas de validación (`server/protocol.py`):
- Paquetes corruptos/truncados, magic o versión inválidos, token faltante o payload PCM con tamaño incorrecto se rechazan sin crashear.
- `FLAG_OPUS` acepta 1..1276 bytes (no requiere longitud par).
- `FLAG_MUTE`/`FLAG_SILENCE` aceptan payload vacío o los 960 bytes PCM normales.
- Token compartido opcional (`--token N` en el servidor): si está activo, los paquetes sin token o con token incorrecto se cuentan como `unauth` y se descartan.

### Secuencia, pérdidas y reconexión

- `seq` permite detectar pérdidas, duplicados y paquetes fuera de orden.
- Duplicados y paquetes atrasados se descartan (no se reproducen fuera de orden).
- Huecos chicos se rellenan con silencio (hasta 10 frames = 100 ms).
- Huecos mayores a 50 frames se tratan como resincronización (reinicio de secuencia/corte largo) y resetean el jitter buffer.
- Si pasan 1500 ms sin paquetes aceptados, la sesión se marca desconectada, se resetea el buffer y se reconecta automáticamente al volver el celular.

### Descubrimiento automático

El servidor anuncia cada 1000 ms por UDP broadcast al puerto **5006**:

```
b"MFDS" + JSON UTF-8
{"magic":"MFDS","name":"NOMBRE-PC","port":5005,"sample_rate":48000,"protocol":2,"codec":"pcm","requires_token":false}
```

La app Android escucha ese puerto, muestra los servidores detectados y permite conectar tocando uno. La IP/puerto/token manual siguen disponibles como override y se recuerdan en `SharedPreferences`.

## Instalación y uso

### 1. Instalar VB-Audio Virtual Cable
Descargalo de https://vb-audio.com/Cable/, instalalo y reiniciá la PC. Vas a ver `CABLE Input` y `CABLE Output`. El servidor elige `CABLE Input` por nombre (case-insensitive), prefiriendo WASAPI y usando MME como fallback; nunca depende de un índice fijo.

### 2. Preparar y correr el servidor (PC)

**Desarrollo (Python):**
```powershell
server\.venv\Scripts\python.exe -m server.main --port 5005
```
Opciones útiles:
```text
--host 0.0.0.0          Interfaz de escucha
--port 5005             Puerto UDP de audio
--device <idx|nombre|default>  Override de salida de audio
--list-devices          Lista dispositivos disponibles y sale
--no-audio              Solo recibe/valida UDP (diagnóstico)
--token 1234            Exige token compartido (0 = deshabilitado)
--codec pcm|opus        Códec anunciado (opus requiere opuslib+libopus)
--no-discovery          No anunciar por broadcast :5006
--no-adaptive-jitter    Desactiva el jitter buffer adaptativo
--no-firewall-check     Omite la verificación/creación de regla de firewall
--firewall-check-only   Solo verifica firewall y sale
```

**Ejecutable Windows (sin Python):**
Distribuí la carpeta completa `dist\MakakinhoServer\` (incluye `_internal\`). Ejecutá:
```powershell
.\MakakinhoServer.exe --port 5005
```
Para regenerarlo después de cambios:
```powershell
server\.venv\Scripts\python.exe -m pip install -r server\requirements-dev.txt
.\scripts\build_windows.ps1 -Clean
```
El servidor verifica/solicita la regla de firewall UDP (UAC) al iniciar. Si se rechaza, imprime el comando manual:
```powershell
New-NetFirewallRule -DisplayName "MakakinhoFalante UDP 5005" -Direction Inbound -Protocol UDP -LocalPort 5005 -Action Allow
```

**Opus opcional:**
```powershell
server\.venv\Scripts\python.exe -m pip install -r server\requirements-opus.txt
# Además, libopus debe estar disponible para opuslib (DLL en PATH en Windows)
server\.venv\Scripts\python.exe -m server.main --codec opus
```
Sin `opuslib`/`libopus` el servidor sigue funcionando en PCM (y en `--codec opus` avisa y sale con error claro). El servidor acepta paquetes `FLAG_OPUS` incluso en modo PCM si Opus está instalado.

### 3. Compilar e instalar el cliente Android
```powershell
cd android-client
.\gradlew.bat :app:assembleDebug
```
Instalá el APK en el teléfono (`app\build\outputs\apk\debug\app-debug.apk`). En la app:
- **IP/puerto/token**: se autocompletan al elegir un servidor detectado; se pueden editar manualmente (por ejemplo la IP RNDIS que muestra `ipconfig` en la PC).
- **Buscar de nuevo**: reinicia la escucha de anuncios broadcast y lista los servidores encontrados.
- **Iniciar / Detener**: arranca el foreground service tipo `microphone`.
- **Silenciar / Activar mic**: mute/unmute en caliente (`FLAG_MUTE`), también visible en el estado.
- **VU meter**: nivel de entrada normalizado (-60..0 dBFS) actualizado 10 veces por segundo.
- **VAD**: por defecto activado; con voz ausente sostenida (~150 ms de hangover) envía paquetes de 16/20 B con `FLAG_SILENCE` en lugar de 960 B de ceros.
- **Opus (experimental)**: disponible en Android 10+; si el dispositivo no tiene encoder Opus, hace fallback automático a PCM.

> En USB tethering la IP RNDIS puede cambiar al reconectar el cable: usá el autodescubrimiento o revalidá con `ipconfig`. La app guarda el último servidor conocido.

### 4. Seleccionar el micrófono en tu app
En Discord, Zoom, OBS, etc., elegí **CABLE Output** como dispositivo de entrada de audio. El stream se abre a 48 kHz estéreo duplicando el mono en L/R, que es el formato esperado por VB-Cable.

## Robustez y calidad (Fase 5)

- **Jitter buffer adaptativo**: prebuffer inicial 120 ms, mínimo 60 ms, máximo 400 ms. Un EWMA de jitter tipo RFC 3550 (alpha 1/16) y los underruns recientes ajustan el objetivo en pasos de 20 ms; al bajar el objetivo nunca se corta el audio que ya está en cola.
- **Compensación de drift de reloj**: si la cola permanece por encima del watermark alto (objetivo + 25%, mínimo 2 frames) durante 20 `pop()` consecutivos se descarta un frame viejo (`drift_drop`); si permanece por debajo del watermark bajo durante 5 `pop()` se duplica el último frame emitido (`drift_ins`). Con relojes reales (~100 ppm) el ajuste es esporádico e imperceptible.
- **Pérdida/reconexión**: timeout de 1500 ms, reset de buffer y secuencia, reconexión automática y cambio de fuente detectado.
- **VAD**: envío mínimo de silencio desde Android; el servidor además respeta `FLAG_MUTE`/`FLAG_SILENCE` de cualquier cliente.
- **Seguridad opcional**: token compartido uint32 validado en `SessionTracker`; la app permite ingresarlo en decimal o hexadecimal (`0x...`).
- **Tests de carga**: `server/tests/test_session.py` simula 2000 frames (20 s) con 1% pérdida, duplicados, reordenamiento y basura, verificando que el buffer quede acotado y la sesión siga viva.

## Extras (Fase 6)

- **Opus**: pipeline opcional extremo a extremo (MediaCodec en Android, `opuslib` en PC) con flag propio en el protocolo. PCM sigue siendo el modo por defecto.
- **Control remoto**: mute/unmute inmediato desde la UI y VU meter en tiempo real vía broadcasts del service.
- **Autodescubrimiento**: anuncio UDP broadcast del servidor + lista de servidores en la app con conexión en un toque, manteniendo override manual y último servidor conocido.
- **Empaquetado**: servidor `--onedir` con PyInstaller (`scripts/build_windows.ps1`, launcher `run_server.py`).
- **Firewall UX**: detección de regla existente, creación con UAC si falta y fallback con comando exacto.

## Tests

```powershell
# Servidor (desde la raíz del repo)
server\.venv\Scripts\python.exe -m pytest server/tests -q

# Cliente Android (tests JVM de protocolo, VAD/VU math)
cd android-client
.\gradlew.bat :app:testDebugUnitTest
```

## Estado

- [x] Fase 0: entorno PC + Android + red configurados
- [x] Fase 1: protocolo UDP + validación + stats
- [x] Fase 2: jitter buffer + reproducción por `sounddevice` hacia CABLE Input
- [x] Fase 3: cliente Android (captura mic, foreground service, envío UDP)
- [x] Fase 4: integración VB-Cable validada (Discord/OBS reconoce CABLE Output)
- [x] Fase 5: jitter adaptativo, drift, reconexión, VAD, token y tests de carga
- [x] Fase 6: Opus opcional, mute/VU meter, autodescubrimiento, empaquetado y documentación
- [x] Firewall Windows: detección/solicitud UAC/fallback manual en el servidor

> Nota: la validación manual del flujo UAC en una PC limpia sin privilegios de administrador queda como verificación recomendada en el equipo destino.
