"""Compila o codigo deste repositorio num unico LOLauto.exe (Nuitka)."""
import os
import subprocess
import sys

RAIZ = os.path.dirname(os.path.abspath(__file__))


def caminho(*partes):
    return os.path.join(RAIZ, *partes)


subprocess.run([
    sys.executable, "-m", "nuitka", "--onefile", "--assume-yes-for-downloads",
    "--windows-console-mode=disable",
    f"--windows-icon-from-ico={caminho('icon.ico')}",
    f"--include-data-files={caminho('icon.ico')}=web/app.ico",
    f"--include-data-files={caminho('web', 'index.html')}=web/index.html",
    f"--include-data-files={caminho('web', 'logo.png')}=web/logo.png",
    f"--output-dir={caminho('build')}", "--output-filename=LOLauto.exe",
    caminho("main.py"),
], check=True)
os.makedirs(caminho("dist"), exist_ok=True)
os.replace(caminho("build", "LOLauto.exe"), caminho("dist", "LOLauto.exe"))
