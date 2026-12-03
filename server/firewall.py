"""Gestión de regla de firewall de Windows para el puerto UDP del servidor.

Este módulo implementa el requisito UX: detectar si la regla existe, crearla con
elevación UAC solo cuando hace falta, y ofrecer fallback manual si no se puede.

Todas las operaciones son específicas de Windows. En otros SO, las funciones
devuelven un resultado "unsupported" para no romper el arranque.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from dataclasses import dataclass


# Prefijo estable para identificar reglas creadas por esta app.
RULE_PREFIX = "MakakinhoFalante UDP"


@dataclass(slots=True)
class FirewallResult:
    """Resultado de una operación de firewall para mostrar al usuario."""

    ok: bool
    status: str  # exists|created|declined|unsupported|error
    message: str
    manual_command: str


def rule_name(port: int) -> str:
    """Nombre explícito y acotado por puerto."""
    return f"{RULE_PREFIX} {int(port)}"


def manual_command(port: int) -> str:
    """Comando PowerShell que el usuario puede ejecutar como Administrador."""
    name = rule_name(port)
    return (
        f'New-NetFirewallRule -DisplayName "{name}" '
        f"-Direction Inbound -Protocol UDP -LocalPort {int(port)} -Action Allow"
    )


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_admin() -> bool:
    """True si el proceso tiene privilegios de administrador."""
    if not is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_powershell(command: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    """Ejecuta un comando PowerShell sin abrir ventana interactiva."""
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def firewall_rule_exists(port: int) -> bool:
    """Verifica si ya hay una regla habilitada que permita UDP entrante en el puerto.

    Usa Get-NetFirewallPortFilter para evitar falsos positivos por nombre. La
    regla puede tener nombre distinto, pero si ya permite este puerto UDP entrante
    no forzamos crear otra.
    """
    if not is_windows():
        return False

    check = (
        f"$port={int(port)}; "
        "$rules = Get-NetFirewallRule -Direction Inbound -Action Allow -Enabled True -ErrorAction SilentlyContinue | "
        "Get-NetFirewallPortFilter | Where-Object { $_.Protocol -eq 'UDP' -and ("
        "$_.LocalPort -eq $port -or $_.LocalPort -eq \"$port\" -or $_.LocalPort -contains \"$port\" -or $_.LocalPort -contains $port"
        ") }; "
        "if ($rules) { exit 0 } else { exit 1 }"
    )
    try:
        proc = _run_powershell(check)
    except Exception:
        return False
    return proc.returncode == 0


def ensure_firewall_rule(port: int, auto_request: bool = True) -> FirewallResult:
    """Asegura que exista una regla de firewall para el puerto UDP.

    - Si ya existe: no hace nada.
    - Si falta y hay privilegios admin: la crea directamente.
    - Si falta y no hay privilegios: solicita elevación UAC (si auto_request).
    - Si el usuario rechaza UAC o falla: devuelve comando manual.
    """
    cmd = manual_command(port)
    name = rule_name(port)

    if not is_windows():
        return FirewallResult(
            ok=True,
            status="unsupported",
            message="La configuración automática de firewall solo aplica en Windows; se omite.",
            manual_command=cmd,
        )

    try:
        if firewall_rule_exists(port):
            return FirewallResult(
                ok=True,
                status="exists",
                message=f"Firewall OK: ya existe una regla UDP entrante para el puerto {int(port)}.",
                manual_command=cmd,
            )
    except Exception as e:
        return FirewallResult(
            ok=False,
            status="error",
            message=f"No se pudo verificar el firewall: {e}",
            manual_command=cmd,
        )

    if not auto_request:
        return FirewallResult(
            ok=False,
            status="missing",
            message=f"Falta regla de firewall para UDP {int(port)}.",
            manual_command=cmd,
        )

    create_cmd = (
        f"$name='{name}'; $port={int(port)}; "
        "Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue; "
        "New-NetFirewallRule -DisplayName $name -Direction Inbound -Protocol UDP -LocalPort $port -Action Allow -Profile Any | Out-Null"
    )

    try:
        if is_admin():
            proc = _run_powershell(create_cmd)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                return FirewallResult(
                    ok=False,
                    status="error",
                    message=f"No se pudo crear la regla de firewall: {detail}",
                    manual_command=cmd,
                )
        else:
            # ShellExecuteW con verbo "runas" dispara UAC. Retorna >32 si OK.
            ps_arg = create_cmd.replace('"', '\\"')
            params = f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "{ps_arg}"'
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", params, None, 0)
            if int(rc) <= 32:
                return FirewallResult(
                    ok=False,
                    status="declined",
                    message=(
                        f"El usuario rechazó o falló la elevación UAC para crear la regla UDP {int(port)}. "
                        "Podés crearla manualmente con el comando indicado."
                    ),
                    manual_command=cmd,
                )
            # El proceso elevado corre async; damos margen breve para que Windows aplique la regla.
            for _ in range(10):
                if firewall_rule_exists(port):
                    break
                time.sleep(0.5)
    except Exception as e:
        return FirewallResult(
            ok=False,
            status="error",
            message=f"Error al configurar firewall: {e}",
            manual_command=cmd,
        )

    if firewall_rule_exists(port):
        return FirewallResult(
            ok=True,
            status="created",
            message=f"Firewall configurado: se creó la regla '{name}' para UDP {int(port)}.",
            manual_command=cmd,
        )

    return FirewallResult(
        ok=False,
        status="error",
        message=(
            f"No se pudo confirmar la regla de firewall para UDP {int(port)} después de la solicitud. "
            "Verificá permisos o usá el comando manual."
        ),
        manual_command=cmd,
    )
