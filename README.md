# MakakinhoFalante 🎙️

Convertí tu celular Android en el micrófono de tu PC con Windows, sin instalar apps de terceros ni drivers dudosos. Vos controlás todo el código: captura, transporte y reproducción.

## ¿Cómo funciona?

```
[Android: captura de audio] --UDP (WiFi/LAN)--> [PC: servidor Python] --> [VB-Audio Virtual Cable] --> [App que uses: Discord, Zoom, OBS, etc.]
```

1. La app Android captura el micrófono con `AudioRecord` y manda el audio en crudo (PCM) por UDP a la PC.
2. El servidor en la PC (Python) recibe los paquetes y los reproduce hacia una interfaz de salida virtual.
3. Esa interfaz virtual aparece en Windows como un micrófono más, seleccionable en cualquier programa.

> **Nota sobre la interfaz virtual:** Windows no permite crear un dispositivo de audio virtual sin un driver de kernel firmado. Por eso usamos [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) (gratuito) como la pieza de "hardware virtual". Todo el resto —captura, transporte, lógica de reproducción— es código propio de este proyecto.

## Requisitos

### PC (Windows 10)
- Python 3.10+
- VB-Audio Virtual Cable
- Dependencias Python: `sounddevice`, `numpy`

### Celular
- Android 8.0+
- Android Studio (para compilar el cliente)

### Red
- PC y celular en la misma red local (WiFi o USB tethering/RNDIS)
- Firewall de Windows debe permitir UDP entrante en el puerto elegido (el server puede solicitarlo automáticamente)

## Estructura del proyecto

```
MakakinhoFalante/
├── server/              # Servidor Python que corre en la PC
│   ├── main.py          # Recibe UDP y reproduce hacia CABLE Input
│   └── requirements.txt
├── android-client/      # App Android que captura y envía el audio
│   └── ...
└── README.md
```

## Instalación

### 1. Instalar VB-Audio Virtual Cable
Descargalo de https://vb-audio.com/Cable/, instalalo y reiniciá la PC. Vas a ver dos nuevos dispositivos de audio: `CABLE Input` y `CABLE Output`.

### 2. Preparar el servidor (PC)

**Opción A - Desarrollo (Python):**
```bash
cd server
pip install -r requirements.txt
python -m server.main --port 5005
```

**Opción B - Ejecutable Windows (sin Python):**
Distribuí la carpeta completa `dist\MakakinhoServer\` (incluye `_internal\`). Ejecutá:
```powershell
.\MakakinhoServer.exe --port 5005
```
El servidor verifica/solicita la regla de firewall UDP (UAC) al iniciar. Si la rechazás, muestra el comando manual.

El servidor reproduce lo recibido hacia `CABLE Input`.

### 3. Instalar y correr el cliente Android
Abrí `android-client/` en Android Studio, compilá e instalá la app en tu teléfono. Ingresá la IP de la PC (en RNDIS/USB tethering, `ipconfig` en la interfaz `Remote NDIS...`) y el puerto, y arrancá la transmisión.

> La IP RNDIS puede cambiar al reconectar USB; verificá con `ipconfig` antes de cada sesión.

### 4. Seleccionar el micrófono en tu app
En Discord, Zoom, OBS, etc., elegí **CABLE Output** como dispositivo de entrada de audio.

## Estado

- [x] Protocolo UDP + validación + stats
- [x] Jitter buffer + reproducción por `sounddevice` hacia CABLE Input
- [x] Cliente Android: captura mic, foreground service, envío UDP
- [x] Integración VB-Cable validada (Discord/OBS reconoce CABLE Output)
- [x] Firewall Windows: detección/solicitud UAC/fallback manual
- [x] Empaquetado servidor `--onedir` (PyInstaller)

## Roadmap / Mejoras pendientes

- [ ] Validación manual UAC en sesión sin admin / PC limpia
- [ ] Reconexión automática y timeout si el celular desaparece
- [ ] Jitter buffer adaptativo y compensación de drift de reloj
- [ ] Token compartido opcional (descartar emisores no autorizados)
- [ ] Compresión con Opus para reducir ancho de banda
- [ ] Control de volumen/mute y VU meter en la app
- [ ] Conexión automática en mobile (descubrir servidor sin tipear IP/puerto; entrada manual como fallback)
- [ ] Autodescubrimiento mDNS/Bonjour o anuncio UDP del servidor
