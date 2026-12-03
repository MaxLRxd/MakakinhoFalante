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
- PC y celular en la misma red WiFi local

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
```bash
cd server
pip install -r requirements.txt
python main.py
```
El servidor queda escuchando en el puerto UDP configurado y reproduce todo lo que recibe hacia `CABLE Input`.

### 3. Instalar y correr el cliente Android
Abrí `android-client/` en Android Studio, compilá e instalá la app en tu teléfono. Ingresá la IP local de tu PC (la ves con `ipconfig` en la terminal de Windows) y el puerto, y arrancá la transmisión.

### 4. Seleccionar el micrófono en tu app
En Discord, Zoom, OBS, etc., elegí **CABLE Output** como dispositivo de entrada de audio.

## Roadmap / Mejoras pendientes

- [ ] Compresión con Opus para reducir ancho de banda
- [ ] Reconexión automática si se corta la red
- [ ] Jitter buffer para suavizar cortes
- [ ] Control de volumen/mute desde la app
- [ ] Empaquetar el servidor como ejecutable (.exe) para no depender de Python instalado
