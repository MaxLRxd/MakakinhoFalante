"""Resolución de dispositivos de salida de audio.

Sounddevice expone dispositivos por índice numérico, pero ese índice cambia
según reinicios, host APIs y hardware conectado. Por eso resolvemos por nombre
+ host API preferida, con fallback seguro.

Este módulo depende de sounddevice/PortAudio; se importa solo cuando hace falta
listar o abrir audio (Fase 2), no en tests de protocolo/jitter buffer puros.
"""

from __future__ import annotations

from dataclasses import dataclass

import sounddevice as sd

from .config import OUTPUT_DEVICE_NAME, PREFERRED_HOST_APIS


@dataclass(slots=True)
class ResolvedDevice:
    """Resultado de la resolución de un dispositivo de salida.

    Guardamos toda la información relevante para loguearla al arrancar. Esto
    ayuda a diagnosticar cuando el audio sale por el dispositivo equivocado.
    """

    index: int
    name: str
    hostapi: str
    max_output_channels: int
    default_samplerate: float


def list_output_devices() -> list[ResolvedDevice]:
    """Devuelve todos los dispositivos que pueden reproducir audio.

    sd.query_devices() sin argumentos lista todos los dispositivos que PortAudio
    ve. Filtramos por max_output_channels > 0 para quedarnos solo con salidas.
    """
    hostapis = sd.query_hostapis()
    devices: list[ResolvedDevice] = []
    for i, d in enumerate(sd.query_devices()):
        max_out = int(d["max_output_channels"])
        if max_out <= 0:
            continue
        api_name = str(hostapis[d["hostapi"]]["name"])
        devices.append(
            ResolvedDevice(
                index=i,
                name=str(d["name"]),
                hostapi=api_name,
                max_output_channels=max_out,
                default_samplerate=float(d["default_samplerate"]),
            )
        )
    return devices


def find_output_device(
    name: str = OUTPUT_DEVICE_NAME,
    preferred_hostapis: tuple[str, ...] = PREFERRED_HOST_APIS,
) -> ResolvedDevice | None:
    """Busca un dispositivo de salida por nombre y preferencia de host API.

    Estrategia:
    1. Filtrar salidas cuyo nombre contenga `name` (case-insensitive).
       Esto matchea "CABLE Input (VB-Audio Virtual Cable)" y también el nombre
       truncado que muestra MME. No matchea "CABLE In 16ch" si buscás "CABLE Input".
    2. Recorrer host APIs en orden de preferencia y devolver la primera coincidencia.
    3. Si ninguna coincide con la API preferida, devolver la primera coincidencia
       por nombre (mejor algo parecido que nada).
    4. Si no hay coincidencias por nombre, devolver None; el llamador decide si
       usa el default del sistema o falla.
    """
    needle = name.lower()
    candidates = [d for d in list_output_devices() if needle in d.name.lower()]

    for api_name in preferred_hostapis:
        for device in candidates:
            if device.hostapi == api_name:
                return device

    if candidates:
        return candidates[0]
    return None


def resolve_output_device(
    requested: str | int | None,
    name: str = OUTPUT_DEVICE_NAME,
    preferred_hostapis: tuple[str, ...] = PREFERRED_HOST_APIS,
) -> ResolvedDevice | None:
    """Resuelve el dispositivo a usar según lo que pidió el usuario.

    Args:
        requested: puede ser
            - None: buscar por nombre/preferencia (comportamiento por defecto).
            - int o string numérico: usar ese índice de sounddevice directamente.
            - string no numérico: buscar por subcadena de nombre.

    Returns:
        ResolvedDevice si se encontró, o None si se pidió default/nada matchea.
        El None para el caso "usar default del sistema" se representa con
        requested == "default".
    """
    if requested is None:
        return find_output_device(name=name, preferred_hostapis=preferred_hostapis)

    # Permitimos --device default para forzar la salida por defecto del sistema.
    if isinstance(requested, str) and requested.strip().lower() == "default":
        return None

    # Si es un entero o un string que parece entero, lo tratamos como índice.
    try:
        index = int(requested)
    except (TypeError, ValueError):
        index = None

    if index is not None:
        # query_devices(index) devuelve info del dispositivo específico.
        # Dejamos que sounddevice levante error si el índice no existe; es mejor
        # fallar explícito que elegir un dispositivo incorrecto en silencio.
        d = sd.query_devices(index)
        hostapis = sd.query_hostapis()
        return ResolvedDevice(
            index=index,
            name=str(d["name"]),
            hostapi=str(hostapis[d["hostapi"]]["name"]),
            max_output_channels=int(d["max_output_channels"]),
            default_samplerate=float(d["default_samplerate"]),
        )

    # String no numérico: búsqueda por nombre dada por el usuario.
    return find_output_device(name=str(requested), preferred_hostapis=preferred_hostapis)


def format_device(device: ResolvedDevice | None) -> str:
    """Formatea un dispositivo para logs legibles."""
    if device is None:
        return "default del sistema"
    return (
        f"[{device.index}] {device.name} | api={device.hostapi} | "
        f"out={device.max_output_channels} | sr={device.default_samplerate:g}"
    )
