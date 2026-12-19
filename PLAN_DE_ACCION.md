# PLAN_DE_ACCION.md — MakakinhoFalante

Plan de acción derivado del análisis técnico del proyecto. El objetivo es pasar de la documentación actual a un MVP funcional end-to-end (Android → UDP → PC → VB-Cable), corrigiendo los riesgos detectados desde el inicio en lugar de arrastrarlos a fases posteriores.

---

## 1. Decisiones técnicas base

Estas decisiones se toman antes de escribir código y aplican a todo el proyecto.

| Tema | Decisión | Motivo |
|------|----------|--------|
| Sample rate | **48000 Hz** en ambos extremos | Coincide con la salida de VB-Cable y evita resampling / fallos de PortAudio |
| Canales | **Mono** | Voz; menos ancho de banda |
| Encoding | **PCM 16-bit little-endian (`<i2`)** | Simple, nativo en Android y numpy |
| Frame de audio | **10 ms** (~960 bytes a 48 kHz mono) | Bajo la MTU, baja latencia, granularidad de jitter buffer |
| Enlace físico | **USB tethering (RNDIS) desde el mismo celular** | La PC no tiene NIC; enlace punto a punto estable, sin WiFi ni hotspot |
| Transporte | **UDP con cabecera propia** | Baja latencia; la cabecera habilita orden, pérdida y métricas |
| Cabecera | `magic(2) + seq(4) + timestamp_ms(8) + payload` | Reordenar, detectar huecos y medir latencia |
| Reproducción PC | **`OutputStream` por callback + ring buffer** | Desacopla red y audio; evita underruns y bloqueos |
| Dispositivo salida | Buscar **`CABLE Input` por nombre** y preferir **Windows WASAPI** (fallback MME), nunca por índice | Los índices cambian entre reinicios y host APIs |
| Android background | **Foreground service tipo `microphone`** | Android 9/11/14 matan la captura en background sin esto |
| Permisos | `RECORD_AUDIO` runtime + `POST_NOTIFICATIONS` (13+) | `RECORD_AUDIO` es permiso peligroso |
| Seguridad | Token compartido opcional en cabecera | Evita inyección de audio en la LAN |

---

## 2. Fases de ejecución

Cada fase tiene entregables, criterio de aceptación y tareas concretas. No avanzar sin cumplir el criterio de la fase anterior.

### Fase 0 — Setup y verificación del entorno

**Objetivo:** confirmar que las piezas externas funcionan antes de escribir lógica.

Tareas:
- [x] Instalar VB-Audio Virtual Cable y reiniciar. Verificar `CABLE Input` y `CABLE Output` en el panel de sonido.
- [x] Verificar Python 3.10+ y crear entorno virtual en `server/`.
- [x] Instalar dependencias: `sounddevice`, `numpy`.
- [x] Verificar `sd.query_devices()` y localizar `CABLE Input`.
- [x] Identificar la IP de la PC en el adaptador RNDIS (`Ethernet 2`): **`<IP_PC_RNDIS>`** (gateway/DHCP `<IP_GATEWAY_CELULAR>`).
- [x] Crear regla de firewall de entrada UDP para el puerto elegido (por defecto 5005), aplicable a todos los perfiles. *(automatizado en server con UAC/fallback; falta validar UAC en sesión sin admin)*
- [x] Crear proyecto Kotlin en Android Studio, API mínima 26, y compilar vacío en el dispositivo.

**Criterio de aceptación:** VB-Cable visible, `sounddevice` lista `CABLE Input`, firewall permite el puerto UDP en el adaptador RNDIS y la app vacía corre en el teléfono.

#### Entorno verificado

Datos del equipo de desarrollo (solo referencia; **no hardcodear índices ni IPs**):

- Python **3.14.3**, venv en `server/.venv`.
- `sounddevice==0.5.6`, `numpy==2.5.5`.
- VB-Audio Virtual Cable instalado. PortAudio enumera cada dispositivo una vez por host API (MME, DirectSound, WASAPI, WDM-KS), por eso aparecen varios `CABLE Input` / `CABLE Output` con índices distintos.
- También aparecen dispositivos de `VB-Audio Point`; no pertenecen a este proyecto, ignorarlos.
- La variante `CABLE In 16ch` no se usa.

##### Topología de red

La PC **no tiene NIC física conectada**. Su única red es el **USB tethering (RNDIS)** del mismo celular que se usa como micrófono:

| Elemento | Valor | Nota |
|----------|-------|------|
| Adaptador | `Ethernet 2` — *Remote NDIS based Internet Sharing Device* | Única interfaz real; usar esta |
| IPv4 PC | `<IP_PC_RNDIS>/24` | IP destino que configura la app del celular |
| Gateway / DHCP / DNS | `<IP_GATEWAY_CELULAR>` | Es el celular |
| `Ethernet` (Intel I219-V) | Desconectada | No usar |
| `vEthernet` | Adaptadores Hyper-V (rangos privados) | No usar |

Consecuencias:

- El audio viaja por **USB-RNDIS**, no por WiFi. No hace falta hotspot ni conectar el celular a una red WiFi.
- La app del celular debe apuntar a **`<IP_PC_RNDIS>:5005`**.
- La IP es **DHCP** y puede cambiar al reconectar el USB: revalidar con `ipconfig` y mantenerla configurable en la app (autodescubrimiento recién en Fase 6).
- El firewall de Windows filtra el UDP entrante **aunque venga por USB**. La red RNDIS suele clasificarse como **Pública**, así que la regla debe cubrir todos los perfiles.
- `ping` no es una prueba válida de conectividad: Windows suele bloquear ICMP entrante. Validar con el servidor UDP de Fase 1.

#### Criterio de selección del dispositivo de salida

El índice cambia entre reinicios y entre host APIs, así que se resuelve en runtime por **nombre + host API**:

1. Filtrar dispositivos con `max_output_channels > 0` cuyo nombre contenga `"cable input"` (case-insensitive). Esto matchea `CABLE Input (VB-Audio Virtual Cable)` y el nombre truncado de MME, y excluye `CABLE In 16ch`.
2. Preferir host API **Windows WASAPI**; fallback a **MME**.
3. Si no hay coincidencia, usar la salida por defecto y avisar en el log.
4. Al iniciar, loguear nombre, índice y host API resueltos para detectar selecciones equivocadas.
5. Permitir override por variable de entorno `MAKAKINHO_OUTPUT_DEVICE` o argumento `--device` para pruebas.

Constantes en `server/config.py`:

```python
OUTPUT_DEVICE_NAME = "CABLE Input"
PREFERRED_HOST_APIS = ("Windows WASAPI", "MME")
SAMPLE_RATE = 48000
CHANNELS = 2
FRAME_MS = 10
```

Resolución en `server/devices.py`:

```python
import sounddevice as sd

def find_output_device(name=OUTPUT_DEVICE_NAME, preferred=PREFERRED_HOST_APIS):
    hostapis = sd.query_hostapis()
    candidates = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0 and name.lower() in d["name"].lower():
            api = hostapis[d["hostapi"]]["name"]
            candidates.append((i, d["name"], api))
    for api_name in preferred:
        for i, dev_name, api in candidates:
            if api == api_name:
                return i
    return candidates[0][0] if candidates else None
```

Nota: VB-Cable es estéreo. Aunque la captura sea mono, abrir el stream con **2 canales y duplicar la muestra en L/R** para que cualquier app que lea `CABLE Output` reciba audio en ambos canales.

---

### Fase 1 — Protocolo y servidor de transporte (sin audio real)

**Objetivo:** validar transporte y framing antes de involucrar audio.

Entregables:
- `server/protocol.py` — definición de cabecera, serialización/deserialización, constantes (`MAGIC`, `seq`, `timestamp`, tamaños).
- `server/main.py` — servidor UDP que recibe, valida `magic` y `len`, e imprime `seq`, timestamp y tamaño.
- `server/requirements.txt`
- `server/tests/test_protocol.py` — round-trip de serialización, paquetes corruptos/truncados.

Tareas:
- [x] Definir formato de cabecera y documentarlo en el código.
- [x] Implementar `encode(seq, timestamp, payload) -> bytes` y `decode(bytes) -> header + payload` con validación.
- [x] Loop UDP con `recvfrom` de tamaño máximo acotado.
- [x] Logging claro: tasa de paquetes, pérdidas estimadas por `seq`, latencia por timestamp.
- [x] Script de prueba `server/tools/send_dummy.py` que envíe frames falsos.

**Criterio de aceptación:** el servidor recibe paquetes del script de prueba, valida la cabecera y reporta secuencia y latencia sin crashear ante paquetes basura.

---

### Fase 2 — Reproducción en PC (jitter buffer + callback)

**Objetivo:** reproducir el audio recibido de forma estable, primero por parlantes.

Entregables:
- `server/jitter_buffer.py` — buffer circular thread-safe (productor UDP, consumidor callback).
- `server/player.py` — `OutputStream` por callback, underrun/overrun handling, selección de dispositivo por nombre.
- `server/main.py` — orquestación: hilo de recepción UDP + stream de audio.

Tareas:
- [x] Implementar ring buffer con capacidad objetivo (ej. 60-120 ms) y pol?tica de arranque/rebuffer.
- [x] Callback de audio que entrega exactamente `frames_per_block` samples; rellenar con silencio ante underrun.
- [x] Descarte de frames viejos ante overrun para mantener latencia acotada.
- [x] Selecci?n de dispositivo: resolver `CABLE Input` por nombre + host API (`Windows WASAPI` ? `MME`), permitir override con `--device`.
- [x] Guardar `len(data) % 2 == 0` antes de `np.frombuffer(dtype='<i2')`.
- [x] M?tricas: latencia de red, nivel de buffer, underruns/overruns.

**Criterio de aceptación:** con el script de prueba (o un WAV reproducido por UDP) se escucha audio continuo sin clicks ni crecimiento de latencia durante 10+ minutos.

---

### Fase 3 — Cliente Android: captura y envío

**Objetivo:** capturar micrófono real y enviar frames de 10 ms por UDP con cabecera.

Entregables:
- Proyecto Android con:
  - `AudioCaptureService` (foreground service, tipo microphone).
  - `UdpSender` (socket reutilizable, envío en coroutine/IO).
  - `AudioRecord` configurado a 48 kHz, mono, PCM 16-bit, lecturas de 10 ms.
  - UI mínima: IP, puerto, botón iniciar/detener, estado.
  - Permisos runtime y notificación persistente.

Tareas:
- [x] Permiso runtime `RECORD_AUDIO` con manejo de denegaci?n.
- [x] Declarar `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_MICROPHONE`, `POST_NOTIFICATIONS`; arrancar servicio foreground tipo `microphone`.
- [x] Captura en hilo/coroutine fuera del main thread.
- [x] Empaquetar con la misma cabecera que `server/protocol.py` y secuencia incremental + timestamp del reloj monot?nico.
- [x] Asegurar que el socket salga por la interfaz de tethering; si la app queda atada a la red por defecto, el micr?fono no llega al PC. *(heur?stica bind misma /24; validar en m?s escenarios)*
- [x] Manejo de `AudioRecord` no inicializado y liberaci?n correcta al detener.
- [ ] (Opcional) Verificar que ADB y USB tethering coexistan; si entran en conflicto, usar depuraci?n inal?mbrica.
- [ ] (Opcional) Selector de input `MIC` / `VOICE_COMMUNICATION` / `UNPROCESSED`.

**Criterio de aceptación:** hablando al celular se escucha la voz en la PC con latencia percibida baja y sin cortes al minimizar la app; los paquetes salen por la interfaz RNDIS (no por datos móviles).

---

### Fase 4 — Integración con VB-Cable

**Objetivo:** enrutar la reproducción a `CABLE Input` y validar en una app real.

Tareas:
- [x] Configurar el servidor para usar `CABLE Input` (ya soportado por nombre) y confirmar en logs.
- [x] En Discord/Zoom/OBS seleccionar **`CABLE Output`** como micrófono.
- [x] Validar con grabación en OBS o llamada de prueba. *(confirmado por usuario en Discord/OBS)*
- [x] Confirmar que el sample rate del stream coincide con VB-Cable (48000).

**Criterio de aceptación:** una app externa reconoce el audio del celular como micrófono sin distorsión ni desincronización.

---

### Fase 5 — Robustez y calidad

**Objetivo:** estabilidad en sesiones largas y redes imperfectas.

Tareas:
- [x] Jitter buffer adaptativo (ajustar objetivo según varianza de llegada).
- [x] Compensación de drift de reloj (drop/insert de frames o resampling adaptativo).
- [x] Detección de pérdida/reconexión: timeout de paquetes, no crashear si el celular desaparece.
- [x] Detección de silencio / VAD opcional para no enviar silencio.
- [x] Tests de carga: paquetes desordenados, duplicados, perdidos y basura.
- [x] Token compartido opcional para descartar emisores no autorizados.

**Criterio de aceptación:** sesión de 30+ minutos sin degradación de latencia, sin crashes ante cortes de red y con recuperación automática.

---

### Fase 6 — Extras

- [x] Compresión Opus (`opuslib` en Python, códec nativo en Android). *(opcional: `--codec opus` + `requirements-opus.txt`; Android MediaCodec 10+ con fallback PCM)*
- [x] Control remoto: mute/unmute y VU meter en la app.
- [x] Autodescubrimiento/conexión automática mobile: evitar ingreso manual de IP/puerto. Opciones a evaluar: mDNS/Bonjour (`_makakinho._udp`), broadcast UDP de anuncio del servidor, QR/código de emparejamiento, o "último servidor conocido" + escaneo rápido. La app debe mostrar servidores detectados, permitir conectar con un toque y conservar override manual. *(broadcast UDP :5006 `MFDS`+JSON, lista en la app, conexión al toque, prefs de último servidor + override manual)*
- [x] Empaquetado del servidor con PyInstaller (incluir hook de PortAudio). *(--onedir, script build_windows.ps1, launcher run_server.py)*
- [x] Documentar protocolo y arquitectura final en `README.md`.

---

## 3. Estructura objetivo del repositorio

```
MakakinhoFalante/
├── server/
│   ├── main.py
│   ├── config.py
│   ├── devices.py
│   ├── protocol.py
│   ├── jitter_buffer.py
│   ├── player.py
│   ├── requirements.txt
│   ├── tools/
│   │   └── send_dummy.py
│   └── tests/
│       └── test_protocol.py
├── android-client/
│   └── app/src/main/java/.../
│       ├── AudioCaptureService.kt
│       ├── UdpSender.kt
│       └── MainActivity.kt
├── README.md
├── IMPLEMENTATION.md
└── PLAN_DE_ACCION.md
```

---

## 4. Matriz de riesgos

| Riesgo | Impacto | Mitigación | Fase |
|--------|---------|------------|------|
| Underruns por jitter de red | Alto | Ring buffer + callback | 2 |
| Latencia creciente por bloqueo | Alto | Desacoplar red y audio | 2 |
| Paquetes desordenados/perdidos | Medio | Seq + timestamp + jitter buffer | 1, 5 |
| Drift de reloj | Medio | Ajuste adaptativo | 5 |
| Android mata captura en background | Alto | Foreground service | 3 |
| App Android no rutea hacia el cliente tethered | Medio | Bind del socket a la IP local RNDIS del celular | 3 |
| IP DHCP cambia al reconectar el USB | Bajo | IP configurable y revalidar con `ipconfig` | 0, 3 |
| Sample rate incompatible con VB-Cable | Medio | 48 kHz fijo | 0, 2 |
| Índice de dispositivo cambia | Bajo | Búsqueda por nombre | 2 |
| Inyección de audio en LAN | Bajo | Token opcional | 5 |
| Firewall bloquea UDP | Bajo | Regla de entrada | 0 |

---

## 5. Métricas de éxito del MVP

- Latencia extremo a extremo **< 150 ms** en enlace USB-RNDIS estable.
- **0 crashes** en sesiones de 30+ minutos.
- Pérdida de paquetes manejada sin cortes audibles.
- Cambio de red del celular no requiere reiniciar el servidor.
- Audio reconocido correctamente por Discord/OBS como micrófono.

---

## 6. Orden de trabajo recomendado (checklist global)

- [x] Fase 0 — Entorno verificado
- [x] Fase 1 — Protocolo + servidor de transporte
- [x] Fase 2 — Reproducción estable con jitter buffer
- [x] Fase 3 — Cliente Android con foreground service
- [x] Fase 4 — Integración con VB-Cable validada
- [x] Fase 5 — Robustez (drift, reconexión, seguridad)
- [x] Fase 6 — Extras y empaquetado
