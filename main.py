"""PaturiSmurfs League Tool: ponto de entrada."""
import os
import sys

import gui
import rotinas

# No .exe sem console nao existe saida padrao
if sys.stderr is None:
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

if __name__ == "__main__":
    gui.iniciar(rotinas)
