# IMPLEMENTATION.md — MakakinhoFalante

Guía técnica para empezar a desarrollar el proyecto. Pensada para ir validando de a partes chicas, sin bloquearse en el driver de audio virtual desde el día uno.

## Orden sugerido de desarrollo

1. **Fase 0 — Setup del entorno**
2. **Fase 1 — Prototipo de transporte (sin audio real)**
3. **Fase 2 — Captura de audio en Android**
4. **Fase 3 — Reproducción en PC hacia dispositivo real**
5. **Fase 4 — Integración con VB-Audio Virtual Cable**
6. **Fase 5 — Robustez (reconexión, jitter, latencia)**
7. **Fase 6 — Extras (compresión, control remoto, empaquetado)**

La idea es que en la Fase 1 ya tengas algo corriendo end-to-end (aunque sea mandando bytes random), y recién en la Fase 4 dependas de VB-Cable.

---

## Fase 0 — Setup del entorno

### PC (Windows 10)
```bash
python --version   # 3.10+
pip install sounddevice numpy
```
Instalar VB-Audio Virtual Cable (https://vb-audio.com/Cable/) y reiniciar. Verificar que aparezcan `CABLE Input` y `CABLE Output` en el panel de sonido de Windows.

### Android
- Android Studio instalado.
- Crear proyecto nuevo: Kotlin, mínimo API 26 (Android 8.0).
- Verificar permisos en `AndroidManifest.xml`:
  ```xml
  <uses-permission android:name="android.permission.RECORD_AUDIO" />
  <uses-permission android:name="android.permission.INTERNET" />
  <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
  ```

### Red
Anotar la IP local de la PC (`ipconfig` → buscar la IPv4 de la red WiFi/RNDIS). Confirmar que el celular esté en la misma red/interfaz y que el firewall de Windows no bloquee el puerto que vayas a usar (ej. UDP 5005).

### Requisito UX: configuración automática de firewall (PC)

La app/servidor de PC debe minimizar la fricción de red para usuarios no técnicos.

- **Detección al iniciar**: verificar si existe una regla de entrada que permita UDP en el puerto configurado (por defecto `5005`).
- **Solicitud automática**: si la regla no existe o no cubre el puerto, solicitar permiso para crearla. En Windows esto requiere elevación (UAC); la app debe pedir elevación solo para esta acción, explicar por qué la necesita y ejecutar únicamente la creación de la regla.
- **Creación de regla**: crear una regla explícita y acotada, por ejemplo `MakakinhoFalante UDP <puerto>` (dirección Entrante, protocolo UDP, puerto local configurado, acción Permitir). No desactivar el firewall ni crear reglas amplias.
- **Feedback al usuario**: informar claramente si la regla ya existe, si se creó correctamente, si el usuario rechazó UAC o si ocurrió un error.
- **Fallback manual**: si no se puede elevar o el usuario rechaza la solicitud, mostrar el comando exacto para ejecutarlo en PowerShell como Administrador, por ejemplo:
  ```powershell
  New-NetFirewallRule -DisplayName "MakakinhoFalante UDP 5005" -Direction Inbound -Protocol UDP -LocalPort 5005 -Action Allow
  ```
- **Cambio de puerto**: si el usuario configura otro puerto, repetir la detección y, de ser necesario, la solicitud para el nuevo puerto.

---

## Fase 1 — Prototipo de transporte (sin audio real)

Objetivo: validar que los paquetes llegan, antes de meter audio.

**Servidor UDP (Python) — `server/main.py`:**
```python
import socket

UDP_IP = "0.0.0.0"
UDP_PORT = 5005

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind((UDP_IP, UDP_PORT))
print(f"Escuchando en {UDP_IP}:{UDP_PORT}")

while True:
    data, addr = sock.recvfrom(4096)
    print(f"Recibidos {len(data)} bytes de {addr}")
```

**Cliente de prueba (puede ser otro script Python o `netcat`)** mandando paquetes dummy a la IP de la PC, puerto 5005, para confirmar conectividad antes de escribir Kotlin.

✅ Criterio de éxito: el servidor imprime los bytes recibidos.

---

## Fase 2 — Captura de audio en Android

Objetivo: capturar PCM del micrófono y mandarlo por UDP, sin preocuparse todavía por cómo suena en la PC.

**Parámetros de audio recomendados para arrancar:**
- Sample rate: 16000 Hz (voz) o 44100 Hz (más fiel, más ancho de banda)
- Encoding: 16-bit PCM
- Canales: Mono

**Esqueleto en Kotlin:**
```kotlin
val sampleRate = 16000
val channelConfig = AudioFormat.CHANNEL_IN_MONO
val audioFormat = AudioFormat.ENCODING_PCM_16BIT
val bufferSize = AudioRecord.getMinBufferSize(sampleRate, channelConfig, audioFormat)

val audioRecord = AudioRecord(
    MediaRecorder.AudioSource.MIC,
    sampleRate, channelConfig, audioFormat, bufferSize
)

val socket = DatagramSocket()
val serverAddress = InetAddress.getByName("IP_DE_LA_PC")
val serverPort = 5005

val buffer = ByteArray(bufferSize)
audioRecord.startRecording()

while (isStreaming) {
    val read = audioRecord.read(buffer, 0, buffer.size)
    if (read > 0) {
        val packet = DatagramPacket(buffer, read, serverAddress, serverPort)
        socket.send(packet)
    }
}
```

**Notas:**
- Correr la captura y el envío en un hilo aparte (o coroutine), nunca en el hilo principal.
- UDP no garantiza entrega ni orden — para audio en LAN suele ser aceptable, pero tenerlo presente para la Fase 5.
- Cuidado con el tamaño de buffer: paquetes muy grandes pueden fragmentarse a nivel IP. Si `bufferSize` da muy grande, mandar en chunks más chicos (ej. 1024-2048 bytes).

✅ Criterio de éxito: el servidor de la Fase 1 recibe bytes reales y consistentes mientras hablás al celular.

---

## Fase 3 — Reproducción en PC hacia dispositivo real

Objetivo: que el servidor reproduzca el PCM recibido hacia cualquier salida de audio (todavía no la virtual), para confirmar que el audio se escucha bien.

**`server/main.py` (versión con reproducción):**
```python
import socket
import sounddevice as sd
import numpy as np

UDP_IP = "0.0.0.0"
UDP_PORT = 5005
SAMPLE_RATE = 16000
CHANNELS = 1

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind((UDP_IP, UDP_PORT))

stream = sd.OutputStream(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype='int16')
stream.start()

print(f"Escuchando en {UDP_IP}:{UDP_PORT}")

while True:
    data, addr = sock.recvfrom(4096)
    audio_chunk = np.frombuffer(data, dtype=np.int16)
    stream.write(audio_chunk)
```

Probar primero con la salida de audio por defecto (parlantes/auriculares de la PC) para confirmar que se escucha claro y sin distorsión.

✅ Criterio de éxito: escuchás tu voz en tiempo real por los parlantes de la PC, hablando desde el celular.

---

## Fase 4 — Integración con VB-Audio Virtual Cable

Objetivo: que el audio recibido salga hacia `CABLE Input`, para que cualquier app lo vea como micrófono (`CABLE Output`).

1. Listar dispositivos disponibles para encontrar el índice de `CABLE Input`:
   ```python
   import sounddevice as sd
   print(sd.query_devices())
   ```
2. Especificar ese dispositivo en el `OutputStream`:
   ```python
   stream = sd.OutputStream(
       samplerate=SAMPLE_RATE,
       channels=CHANNELS,
       dtype='int16',
       device=<índice_de_CABLE_Input>
   )
   ```
3. En Discord/Zoom/OBS, configurar el micrófono de entrada como **CABLE Output**.

✅ Criterio de éxito: en una llamada de prueba (ej. a vos mismo, o grabando con OBS), se escucha el audio que viene del celular.

---

## Fase 5 — Robustez

Una vez que el flujo básico funciona, atacar estos problemas en orden de impacto:

- **Reconexión automática**: si el celular pierde WiFi o cierra la app, el servidor no debería crashear — manejar timeouts y reintentos.
- **Jitter buffer**: UDP puede entregar paquetes desordenados o con huecos. Un buffer chico (ej. acumular 2-3 paquetes antes de reproducir) suaviza cortes a costa de un poco más de latencia.
- **Detección de silencio / VAD**: opcional, para no gastar ancho de banda mandando silencio constante.
- **Logging de latencia**: timestamp en cada paquete (celular) vs. hora de reproducción (PC) para medir el delay real.

## Fase 6 — Extras

- **Compresión Opus**: reducir ancho de banda si vas a usar datos móviles o WiFi débil (librerías: `opuslib` en Python, códecs nativos en Android).
- **Control remoto**: botón de mute/unmute, indicador de nivel de audio (VU meter) en la app.
- **Empaquetado del servidor**: `pyinstaller` para generar un `.exe` y no depender de Python instalado en la PC.
- **Conexión automática mobile**: la app Android no debería requerir tipear IP/puerto en el flujo normal. Evaluar mDNS/Bonjour, anuncio UDP broadcast/multicast del servidor, QR/código de emparejamiento o reconexión al último servidor conocido. UX objetivo: detectar servidor, mostrarlo en lista, conectar con un toque y mantener entrada manual como fallback/override.
- **UX de firewall en PC**: implementar el flujo automático de detección/solicitud UAC/creación de regla y el fallback manual documentado arriba.

---

## Checklist rápido de progreso

- [x] Fase 0: entorno PC + Android + red configurados
- [x] Fase 1: UDP dummy funcionando
- [x] Fase 2: Android manda PCM real
- [x] Fase 3: PC reproduce por parlantes
- [x] Fase 4: PC reproduce por CABLE Input, app externa lo reconoce como mic
- [x] Fase 5: reconexión + jitter buffer
- [x] Fase 6: extras según necesidad
