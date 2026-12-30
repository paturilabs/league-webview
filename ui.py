"""Mensagens das rotinas: cada thread entrega as suas ao painel de Atividade."""
import threading
from contextlib import contextmanager

_local = threading.local()


@contextmanager
def coletar(receber):
    _local.receber = receber
    try:
        yield
    finally:
        _local.receber = None


def _enviar(tipo, msg, extra=""):
    receber = getattr(_local, "receber", None)
    if receber:
        receber(tipo, msg, extra)


def ok(msg, extra=""):
    _enviar("ok", msg, extra)


def falha(msg, extra=""):
    _enviar("falha", msg, extra)


def aviso(msg, extra=""):
    _enviar("aviso", msg, extra)


def nada(msg):
    _enviar("nada", msg)


def destaque(msg):
    _enviar("destaque", msg)


def numero(valor):
    return f"{valor:,}".replace(",", ".")


def cortar(texto, tamanho):
    texto = str(texto)
    return texto if len(texto) <= tamanho else texto[:tamanho - 1] + "…"
