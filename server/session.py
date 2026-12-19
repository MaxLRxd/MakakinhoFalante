"""Estado de la sesión de recepción UDP (Fase 5).

Esta clase contiene la lógica pura de secuencia, autenticación, jitter,
pérdidas y reconexión. Se mantiene separada de sockets/audio para poder
probarla con tests de carga deterministas y para que `main.py` quede como
orquestación delgada.

Decisiones:
- Paquetes duplicados o atrasados (out-of-order) se cuentan y se descartan:
  reproducirlos fuera de orden genera clicks y agrava el jitter.
- Un hueco chico de secuencia se rellena con silencio (hasta MAX_PAD_FRAMES).
- Un hueco grande (RESYNC_GAP_FRAMES) indica reinicio de la fuente o corte
  largo: se resincroniza la secuencia y se pide reset del jitter buffer.
- El jitter se estima con el algoritmo EWMA tipo RFC 3550 usando la diferencia
  entre timestamp del emisor y hora de llegada (el offset de relojes se cancela
  al restar arribos consecutivos).
- Si no llegan paquetes aceptados por RECONNECT_TIMEOUT_MS, la sesión se marca
  desconectada y queda lista para reconectar automáticamente.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .config import (
    MAX_LOSS_PAD_FRAMES,
    RECONNECT_TIMEOUT_MS,
    RESYNC_GAP_FRAMES,
)
from .protocol import Packet, seq_diff

_SEQ_MASK = 0xFFFFFFFF
_JITTER_ALPHA = 1.0 / 16.0


@dataclass(slots=True)
class PacketOutcome:
    """Resultado de procesar un paquete en la sesión."""

    accepted: bool
    reason: str
    push_payload: bool = False
    pad_frames: int = 0
    lost: int = 0
    just_connected: bool = False
    resync: bool = False
    reset_buffer: bool = False


@dataclass(slots=True)
class IntervalStats:
    """Contadores del intervalo (desde el último snapshot)."""

    rx: int
    lost: int
    dup: int
    ooo: int
    bad: int
    unauth: int
    resync: int
    jitter_ms: float
    connected: bool
    source: tuple[str, int] | None


class SessionTracker:
    """Máquina de estado de una sesión de audio UDP entrante."""

    def __init__(
        self,
        timeout_ms: int = RECONNECT_TIMEOUT_MS,
        token: int = 0,
        max_pad_frames: int = MAX_LOSS_PAD_FRAMES,
        resync_gap_frames: int = RESYNC_GAP_FRAMES,
        jitter_alpha: float = _JITTER_ALPHA,
    ) -> None:
        self.timeout_ms = timeout_ms
        self._token = token & _SEQ_MASK
        self._max_pad_frames = max(0, max_pad_frames)
        self._resync_gap_frames = max(1, resync_gap_frames)
        self._jitter_alpha = jitter_alpha

        self.connected = False
        self.source: tuple[str, int] | None = None
        self.expected_seq: int | None = None
        self.last_packet_at: float | None = None
        self.jitter_ms = 0.0
        self._last_transit_ms: float | None = None

        self._rx = 0
        self._lost = 0
        self._dup = 0
        self._ooo = 0
        self._bad = 0
        self._unauth = 0
        self._resync = 0

    # ------------------------------------------------------------------
    # Entrada de paquetes
    # ------------------------------------------------------------------
    def mark_bad(self) -> None:
        """Cuenta un paquete que no pasó la validación de protocolo."""
        self._bad += 1

    def on_packet(
        self,
        pkt: Packet,
        addr: tuple[str, int],
        now: float | None = None,
    ) -> PacketOutcome:
        """Procesa un paquete ya decodificado y devuelve la acción a tomar."""
        if now is None:
            now = time.monotonic()

        if self._token and pkt.token != self._token:
            self._unauth += 1
            return PacketOutcome(accepted=False, reason="unauth")

        is_new_source = self.source is not None and addr != self.source
        if not self.connected or is_new_source:
            reset_buffer = is_new_source or not self.connected
            self._start_connection(addr, now)
            self.expected_seq = (pkt.seq + 1) & _SEQ_MASK
            self._rx += 1
            self._update_jitter(pkt, now)
            return PacketOutcome(
                accepted=True,
                reason="connected",
                push_payload=True,
                just_connected=True,
                reset_buffer=reset_buffer,
            )

        assert self.expected_seq is not None
        diff = seq_diff(pkt.seq, self.expected_seq)

        if diff == 0:
            self.expected_seq = (pkt.seq + 1) & _SEQ_MASK
            self.last_packet_at = now
            self._rx += 1
            self._update_jitter(pkt, now)
            return PacketOutcome(accepted=True, reason="ok", push_payload=True)

        if diff > 0:
            # Hueco hacia adelante: pérdida o salto de secuencia.
            self.expected_seq = (pkt.seq + 1) & _SEQ_MASK
            self.last_packet_at = now
            self._rx += 1
            self._lost += diff

            if diff > self._resync_gap_frames:
                # Corte largo / reinicio de la fuente: no rellenamos cientos
                # de frames de silencio, resincronizamos directamente.
                self._resync += 1
                self._last_transit_ms = None
                self._update_jitter(pkt, now)
                return PacketOutcome(
                    accepted=True,
                    reason="resync",
                    push_payload=True,
                    lost=diff,
                    resync=True,
                    reset_buffer=True,
                )

            self._update_jitter(pkt, now)
            return PacketOutcome(
                accepted=True,
                reason="ok",
                push_payload=True,
                pad_frames=min(diff, self._max_pad_frames),
                lost=diff,
            )

        # diff < 0: paquete viejo (out-of-order) o duplicado. Se descarta.
        if diff == -1:
            self._dup += 1
            return PacketOutcome(accepted=False, reason="duplicate")
        self._ooo += 1
        return PacketOutcome(accepted=False, reason="out_of_order")

    # ------------------------------------------------------------------
    # Timeout / reconexión
    # ------------------------------------------------------------------
    def check_timeout(self, now: float | None = None) -> bool:
        """Marca desconectada la sesión si expiró el timeout. True si cambió."""
        if now is None:
            now = time.monotonic()
        if (
            self.connected
            and self.last_packet_at is not None
            and (now - self.last_packet_at) * 1000.0 > self.timeout_ms
        ):
            self.disconnect()
            return True
        return False

    def disconnect(self) -> None:
        """Resetea el estado de flujo pero conserva los contadores."""
        self.connected = False
        self.source = None
        self.expected_seq = None
        self.last_packet_at = None
        self._last_transit_ms = None
        self.jitter_ms = 0.0

    def _start_connection(self, addr: tuple[str, int], now: float) -> None:
        self.connected = True
        self.source = addr
        self.last_packet_at = now
        self._last_transit_ms = None
        self.jitter_ms = 0.0

    def _update_jitter(self, pkt: Packet, now: float) -> None:
        transit_ms = now * 1000.0 - float(pkt.timestamp_ms)
        if self._last_transit_ms is None:
            self._last_transit_ms = transit_ms
            return
        delta = transit_ms - self._last_transit_ms
        self._last_transit_ms = transit_ms
        self.jitter_ms += (abs(delta) - self.jitter_ms) * self._jitter_alpha

    # ------------------------------------------------------------------
    # Métricas
    # ------------------------------------------------------------------
    def snapshot(self, reset: bool = True) -> IntervalStats:
        stats = IntervalStats(
            rx=self._rx,
            lost=self._lost,
            dup=self._dup,
            ooo=self._ooo,
            bad=self._bad,
            unauth=self._unauth,
            resync=self._resync,
            jitter_ms=self.jitter_ms,
            connected=self.connected,
            source=self.source,
        )
        if reset:
            self._rx = 0
            self._lost = 0
            self._dup = 0
            self._ooo = 0
            self._bad = 0
            self._unauth = 0
            self._resync = 0
        return stats
