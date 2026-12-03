"""Launcher para ejecución directa y empaquetado PyInstaller.

Usa imports absolutos del paquete `server` para evitar problemas con imports
relativos cuando se ejecuta como script/EXE.
"""

from server.main import main


if __name__ == "__main__":
    main()
