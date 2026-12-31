"""Ritmo adaptativo para rotinas em massa (compra de campeoes, limpeza de amigos).

Nao existe limite publicado para estes endpoints, entao o intervalo e ajustado
pela resposta do servidor: encurta aos poucos enquanto da certo, dobra quando
vem um limite e lembra onde bateu para nao voltar a apertar logo em seguida.
"""
import random
import time

import config
from lcu import LCUError

ESPERA_MAX = 60.0          # pausa maxima quando o servidor nao diz quanto esperar
RETRY_AFTER_MAX = 300.0    # teto de seguranca para o que o servidor pedir
LIMITES_MAX = 20           # limites seguidos antes de desistir
# A loja recusa com 500 "Unsuccessful purchase request" quando passa do limite
_SINAIS = ("unsuccessful purchase", "429", "too many requests", "rate limit", "rate_limit", "ratelimit")


def eh_limite(exc):
    # Olha so o status e o corpo: a rota pode conter "429" (id de amigo, por exemplo)
    corpo = (exc.corpo or "").lower()
    return exc.status in (429, 503) or any(s in corpo for s in _SINAIS)


class Ritmo:
    def __init__(self, nome, inicial, minimo, maximo):
        self.nome = nome
        self.intervalo = inicial
        self.minimo = minimo
        self.maximo = maximo
        self.piso = minimo      # menor intervalo permitido no momento
        self.seguidos = 0       # limites sem nenhum sucesso no meio
        self.acertos = 0
        self.pausa_ate = 0.0

    def sucesso(self):
        self.seguidos = 0
        self.acertos += 1
        self.intervalo = max(self.piso, self.intervalo * 0.92)
        if self.acertos >= 20:  # muito tempo sem limite: volta a testar mais rapido
            self.piso = max(self.minimo, self.piso * 0.9)
            self.acertos = 0

    def desacelerar(self):
        self.intervalo = min(self.maximo, self.intervalo * 1.5)

    def limite(self, retry_after=None):
        """Registra um limite e retorna quantos segundos esperar."""
        self.seguidos += 1
        self.acertos = 0
        if self.seguidos == 1:
            self.piso = min(self.maximo, self.intervalo * 1.25)
        self.intervalo = min(self.maximo, self.intervalo * 2)
        if retry_after:
            return min(retry_after, RETRY_AFTER_MAX) + 0.5
        return min(ESPERA_MAX, 5 * 2 ** (self.seguidos - 1)) + random.uniform(0, 1)

    def pausar(self, segundos):
        self.pausa_ate = time.monotonic() + segundos
        time.sleep(segundos)

    @property
    def pausa_restante(self):
        return max(0, round(self.pausa_ate - time.monotonic()))

    def aguardar(self):
        time.sleep(self.intervalo * random.uniform(0.9, 1.15))

    def executar(self, acao, ao_pausar=None):
        """Executa acao(); em caso de limite, espera e repete a mesma acao.
        Outros erros (ou limite insistente) sobem para quem chamou."""
        while True:
            try:
                resultado = acao()
            except LCUError as exc:
                limitado = eh_limite(exc)
                if limitado and self.seguidos < LIMITES_MAX:
                    espera = self.limite(exc.retry_after)
                    self.registrar(exc, espera)
                    if ao_pausar:
                        ao_pausar(espera)
                    self.pausar(espera)
                    continue
                if exc.status == 500:
                    self.desacelerar()
                self.registrar(exc, None)
                raise
            self.sucesso()
            return resultado

    def anotar(self, texto):
        try:
            with open(config.caminho_local("ritmo.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {self.nome} {texto}\n")
        except OSError:
            pass

    def registrar(self, exc, espera):
        # Historico local das recusas, para calibrar o ritmo com dados reais
        self.anotar(f"status={exc.status} "
                    f"retry_after={exc.retry_after} intervalo={self.intervalo:.1f} "
                    f"espera={'-' if espera is None else f'{espera:.1f}'} "
                    f"corpo={(exc.corpo or exc.mensagem)[:300]!r}")
