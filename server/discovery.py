"""Anuncio UDP broadcast para autodescubrimiento del servidor (Fase 6).

El servidor envía periódicamente un datagrama al puerto DISCOVERY_PORT con:
    b"MFDS" + JSON UTF-8
La app Android escucha ese puerto, lista los servidores detectados y permite
conectar con un toque conservando la IP/puerto manual como override.
"""

from __future__ import annotations

import json

from .config import DISCOVERY_MAGIC


def build_announcement(
    name: str,
    port: int,
    sample_rate: int,
    codec: str = "pcm",
    requires_token: bool = False,
    protocol: int = 2,
) -> bytes:
    """Arma el datagrama de anuncio que consume la app Android."""
    payload = json.dumps(
        {
            "magic": "MFDS",
            "name": name,
            "port": int(port),
            "sample_rate": int(sample_rate),
            "protocol": int(protocol),
            "codec": codec,
            "requires_token": bool(requires_token),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return DISCOVERY_MAGIC + payload


def parse_announcement(data: bytes) -> dict | None:
    """Parsea un anuncio; devuelve None si no es válido."""
    if not data.startswith(DISCOVERY_MAGIC):
        return None
    try:
        obj = json.loads(data[len(DISCOVERY_MAGIC):].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(obj, dict) or obj.get("magic") != "MFDS":
        return None
    if not isinstance(obj.get("name"), str):
        return None
    port = obj.get("port")
    if not isinstance(port, int) or not (1 <= port <= 65535):
        return None
    return obj
