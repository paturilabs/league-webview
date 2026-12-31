"""Interface em janela: servidor local + pagina aberta no modo aplicativo do Edge.

A logica de automacao fica no rotinas.py; aqui so se traduz clique em chamada.
O servidor escuta apenas em 127.0.0.1 e exige um token sorteado a cada execucao.
"""
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import config
import log_cleaner
import ui
from lcu import LCU, LCUError

PASTA_WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
SEM_SINAL_MAX = 180     # segundos sem a pagina dar sinal ate encerrar


class Recusa(Exception):
    """Pedido que nao pode ser atendido agora; a mensagem vai para a tela."""


class Controle:
    """Estado compartilhado entre a janela e as rotinas."""

    def __init__(self, app):
        self.app = app                  # o modulo rotinas
        self.trava = threading.RLock()  # protege a conexao usada pela janela
        self._lcu = None
        self._tentou = 0.0
        self._conta = None
        self._lida = 0.0
        self._icones = {}
        self.diario = []                # (numero, tipo, mensagem, detalhe)
        self.ocupado = None             # nome da acao longa em andamento
        self.aram = None
        self.sinal = time.monotonic()

    # --- conexao e leitura ---------------------------------------------------

    def lcu(self):
        with self.trava:
            if self._lcu is None and time.monotonic() - self._tentou > 3:
                self._tentou = time.monotonic()
                try:
                    self._lcu = LCU()
                except LCUError:
                    pass
            if self._lcu is None:
                raise Recusa("Abra o League e faca login para usar esta opcao.")
            return self._lcu

    def conta(self):
        with self.trava:
            # Durante a compra o cliente esta ocupado: consulta bem menos
            if time.monotonic() - self._lida < (15 if self.app.compra_campeoes.rodando else 2):
                return self._conta
            self._lida = time.monotonic()
            try:
                lcu = self.lcu()
                eu, carteira = lcu.summoner(), lcu.wallet()
                self._conta = {
                    "nome": eu.get("gameName") or "?", "tag": eu.get("tagLine") or "?",
                    "nivel": eu.get("summonerLevel"), "icone": eu.get("profileIconId"),
                    "essencia": self.app._be_balance(carteira), "rp": carteira.get("RP", 0),
                }
            except Recusa:
                self._conta = None
            except LCUError:
                # Cliente fechou ou esta ocupado: descarta a conexao e tenta de novo depois
                self._lcu, self._conta = None, None
            return self._conta

    def anotar(self, tipo, msg, extra=""):
        with self.trava:
            numero = self.diario[-1][0] + 1 if self.diario else 1
            self.diario.append((numero, tipo, str(msg), str(extra)))
            del self.diario[:-200]

    def estado(self, desde):
        self.sinal = time.monotonic()
        app = self.app
        compra, amigos, np_ = app.compra_campeoes, app.limpeza_amigos, app.monitor_solicitacoes
        conta = self.conta()
        with self.trava:
            diario = [list(linha) for linha in self.diario if linha[0] > desde]
        return {
            "conta": conta, "ocupado": self.ocupado, "diario": diario,
            "compra": {"ativa": compra.thread is not None, "rodando": compra.rodando,
                       "feito": compra.comprados, "total": compra.total, "gasto": compra.gasto,
                       "pausa": compra.ritmo.pausa_restante if compra.rodando else 0, "erro": compra.erro},
            "amigos": {"ativa": amigos.thread is not None, "rodando": amigos.rodando,
                       "feito": amigos.removidos, "restantes": amigos.restantes,
                       "pausa": amigos.ritmo.pausa_restante if amigos.rodando else 0, "erro": amigos.erro},
            "np": {"rodando": np_.rodando, "feito": np_.deletadas, "erro": np_.erro},
            "aram": self.aram.estado() if self.aram else None,
        }

    def icone(self, tipo, numero):
        chave = (tipo, numero)
        if chave not in self._icones:
            pasta, ext = {"campeao": ("champion-icons", "png"), "perfil": ("profile-icons", "jpg")}[tipo]
            with self.trava:
                lcu = self.lcu()
                resposta = lcu.session.get(f"{lcu.base}/lol-game-data/assets/v1/{pasta}/{numero}.{ext}",
                                           timeout=15)
            if not resposta.ok:
                raise Recusa("sem imagem")
            self._icones[chave] = (resposta.content, resposta.headers.get("Content-Type", "image/png"))
        return self._icones[chave]

    # --- acoes ---------------------------------------------------------------

    def em_segundo_plano(self, nome, tarefa):
        """Roda uma acao longa, uma de cada vez, levando as mensagens para o diario."""
        with self.trava:
            if self.ocupado:
                raise Recusa(f"Aguarde terminar: {self.ocupado}.")
            self.ocupado = nome

        def executar():
            self.anotar("titulo", nome)
            try:
                with ui.coletar(self.anotar):
                    tarefa()
            except LCUError as exc:
                self.anotar("falha", "Erro ao falar com o cliente", self.app._erro(exc))
            except Exception as exc:    # a janela nao pode ficar presa em "ocupado"
                self.anotar("falha", "Erro inesperado", str(exc))
            finally:
                self.ocupado = None
                self._lida = 0.0

        threading.Thread(target=executar, daemon=True).start()

    def _sem_compra(self):
        if self.app.compra_campeoes.rodando:
            raise Recusa("Compra de campeoes em andamento. Aguarde terminar.")

    def campeoes(self):
        with self.trava:
            lista = self.app._lista_campeoes(self.lcu())
        favoritos = set(config.get_favoritos())
        for c in lista:
            c["favorito"] = c["id"] in favoritos
        lista.sort(key=lambda c: c["nome"].casefold())
        return {"campeoes": lista, "funcoes": self.app.FUNCOES_CAMPEAO,
                "funcao": config.get_funcao_preferida() or ""}

    def favorito(self, id, marcado):
        with self.trava:
            ids = set(config.get_favoritos())
            ids.add(int(id)) if marcado else ids.discard(int(id))
            config.set_favoritos(sorted(ids))
        return {"total": len(ids)}

    def _plano(self, modo, funcao=""):
        with self.trava:
            lcu = self.lcu()
            if modo == "favoritos":
                marcados = set(config.get_favoritos())
                if not marcados:
                    raise Recusa("Nenhum favorito marcado.")
                return self.app.plan_buy(lcu, apenas=marcados)
            if funcao and funcao not in self.app.FUNCOES_CAMPEAO:
                raise Recusa("Funcao desconhecida.")
            config.set_funcao_preferida(funcao)
            return self.app.plan_buy(lcu, funcao_preferida=funcao or None)

    def plano(self, modo, funcao=""):
        plano, gasto, saldo, fora = self._plano(modo, funcao)
        return {"itens": [{"id": item["itemId"], "nome": self.app._champion_name(item), "preco": preco[0]}
                          for item, preco in plano],
                "gasto": gasto, "saldo": saldo, "fora": len(fora), "maisBarato": min(fora) if fora else None}

    def comprar(self, modo, funcao="", ids=()):
        self._sem_compra()
        if self.ocupado:
            raise Recusa(f"Aguarde terminar: {self.ocupado}.")
        plano = self._plano(modo, funcao)[0]
        # So compra o que o usuario viu na confirmacao
        plano = [p for p in plano if p[0]["itemId"] in set(ids)]
        if not plano:
            raise Recusa("Nada para comprar.")
        self.app.compra_campeoes.iniciar(plano)
        self.anotar("ok", "Compra iniciada", f"{len(plano)} campeao(oes)")
        return {}

    def compra_parar(self):
        self.app.compra_campeoes.parar()
        self.anotar("aviso", "Compra interrompida")
        return {}

    def essencia(self):
        self._sem_compra()
        self.lcu()
        self.em_segundo_plano("Juntar essencia", lambda: self.app.fluxo_essencia(LCU()))
        return {}

    def nick(self, nick):
        self.lcu()
        nick = str(nick).strip()
        if not 3 <= len(nick) <= 16:
            raise Recusa("O nick deve ter entre 3 e 16 caracteres.")
        self.em_segundo_plano("Mudar nick", lambda: self.app.mudar_nick(LCU(), nick))
        return {}

    def amigos_contar(self):
        with self.trava:
            return {"total": len(self.lcu().friends())}

    def amigos_limpar(self):
        if self.app.limpeza_amigos.rodando:
            raise Recusa("A limpeza ja esta em andamento.")
        with self.trava:
            amigos = self.lcu().friends()
        if not amigos:
            raise Recusa("A lista de amigos ja esta vazia.")
        self.app.limpeza_amigos.iniciar(amigos)
        self.anotar("ok", "Limpeza de amigos iniciada", f"{len(amigos)} amigo(s)")
        return {}

    def np(self, ligado):
        monitor = self.app.monitor_solicitacoes
        if ligado:
            self.lcu()
            if not monitor.rodando:
                monitor.iniciar()
        else:
            monitor.parar()
        self.anotar("ok" if ligado else "nada", "Nao perturbe " + ("ligado" if ligado else "desligado"))
        return {}

    def ux(self):
        self._sem_compra()
        self.lcu()
        self.em_segundo_plano("Reiniciar interface", lambda: self.app.fluxo_reiniciar_ux(LCU()))
        return {}

    def logs_processos(self):
        return {"processos": sorted({nome for _, nome in log_cleaner.list_running_processes()})}

    def logs_listar(self, modo):
        entradas, total = self._limpeza(modo, remover=False)
        return {"total": log_cleaner.format_bytes(total),
                "itens": [[log_cleaner.format_bytes(e.size_bytes), e.path] for e in entradas]}

    def _limpeza(self, modo, remover):
        if modo not in ("extended", "aggressive"):
            raise Recusa("Perfil desconhecido.")
        amplo = modo == "aggressive"
        resultado = log_cleaner.execute_cleanup(modo, close_processes=True, include_user_temp=amplo,
                                                include_windows_temp=amplo, remove=remover)
        if remover:
            self.anotar("ok", f"Removidos {resultado['removed_count']} item(ns)",
                        f"{log_cleaner.format_bytes(resultado['freed_bytes'])} liberado(s)")
        return resultado["entries"], resultado["total_bytes"]

    def logs_limpar(self, modo):
        self.em_segundo_plano("Limpar logs e cache", lambda: self._limpeza(modo, remover=True))
        return {}

    def aram_iniciar(self):
        self.lcu()
        if not (self.aram and self.aram.rodando):
            self.aram = Roleta(self.app)
        return {}

    def aram_parar(self):
        if self.aram:
            self.aram.parar.set()
        self.aram = None
        return {}

    def aram_travar(self, id):
        self.aram_parar()
        time.sleep(0.7)     # deixa a ultima troca da roleta terminar
        with self.trava:
            lcu = self.lcu()
            sessao = lcu.champ_select()
            if not sessao:
                raise Recusa("A selecao de campeao ja acabou.")
            if self.app._meu_campeao(sessao) != int(id):
                lcu.bench_swap(int(id))
        self.anotar("ok", "Campeao travado")
        return {}


class Roleta:
    """Roleta do ARAM: troca sem parar entre os campeoes da bancada."""

    def __init__(self, app):
        self.app = app
        self.parar = threading.Event()
        self.pool = []
        self.na_selecao = False
        self.thread = threading.Thread(target=self._executar, daemon=True)
        self.thread.start()

    @property
    def rodando(self):
        return self.thread.is_alive()

    def estado(self):
        return {"rodando": self.rodando, "naSelecao": self.na_selecao, "pool": self.pool}

    def _executar(self):
        try:
            lcu = LCU()
        except LCUError:
            return
        while not self.parar.is_set():
            sessao = lcu.champ_select()
            if not sessao:
                if self.na_selecao:     # a selecao acabou
                    return
                self.parar.wait(1)
                continue
            self.na_selecao = True
            banco = [c["championId"] for c in sessao.get("benchChampions") or [] if c.get("championId")]
            meu = self.app._meu_campeao(sessao)
            # Ordem fixa: o que ja apareceu nao muda de lugar na tela
            atuais = set(banco) | ({meu} if meu else set())
            self.pool = [c for c in self.pool if c in atuais] + sorted(atuais - set(self.pool))
            for alvo in banco:
                if self.parar.is_set():
                    return
                try:
                    lcu.bench_swap(alvo)
                except LCUError:
                    pass
            self.parar.wait(0.6)


ACOES = ("favorito", "plano", "comprar", "compra_parar", "essencia", "nick", "amigos_contar", "amigos_limpar",
         "np", "ux", "logs_processos", "logs_listar", "logs_limpar",
         "aram_iniciar", "aram_parar", "aram_travar")


def _ler(nome):
    with open(os.path.join(PASTA_WEB, nome), "rb") as f:
        return f.read()


def criar_servidor(controle, token):
    # Lidos uma vez: a limpeza "Aggressive" pode apagar a pasta temporaria do .exe
    estaticos = {"/": (_ler("index.html"), "text/html; charset=utf-8"),
                 "/logo.png": (_ler("logo.png"), "image/png")}
    # Icone da janela: o do League, quando existir (a pagina funciona sem ele)
    if os.path.isfile(os.path.join(PASTA_WEB, "app.ico")):
        estaticos["/app.ico"] = (_ler("app.ico"), "image/x-icon")

    class Pedido(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _responder(self, codigo, corpo, tipo="application/json", cache="no-store"):
            if not isinstance(corpo, bytes):
                corpo = json.dumps(corpo).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(corpo)

        def _local(self):
            # Recusa outro nome de host (DNS rebinding)
            porta = self.server.server_address[1]
            return self.headers.get("Host") == f"127.0.0.1:{porta}"

        def _atender(self, funcao):
            try:
                funcao()
            except Recusa as exc:
                self._responder(409, {"erro": str(exc)})
            except LCUError as exc:
                self._responder(502, {"erro": "O cliente do League nao respondeu: " + controle.app._erro(exc)})
            except (BrokenPipeError, ConnectionError):
                pass
            except Exception as exc:
                self._responder(500, {"erro": str(exc)})

        def do_GET(self):
            url = urlparse(self.path)
            consulta = parse_qs(url.query)
            if not self._local():
                return self._responder(403, {})
            if url.path in estaticos:
                return self._responder(200, *estaticos[url.path])
            autorizado = secrets.compare_digest(
                self.headers.get("X-Token") or consulta.get("t", [""])[0], token)
            if not autorizado:
                return self._responder(403, {})

            def rota():
                partes = url.path.strip("/").split("/")
                if url.path == "/api/estado":
                    self._responder(200, controle.estado(int(consulta.get("desde", ["0"])[0])))
                elif url.path == "/api/campeoes":
                    self._responder(200, controle.campeoes())
                elif len(partes) == 3 and partes[0] == "icone" and partes[2].isdigit():
                    dados, tipo = controle.icone(partes[1], int(partes[2]))
                    self._responder(200, dados, tipo, "max-age=86400")
                else:
                    self._responder(404, {})

            self._atender(rota)

        def do_POST(self):
            nome = urlparse(self.path).path.removeprefix("/api/")
            if not (self._local() and secrets.compare_digest(self.headers.get("X-Token") or "", token)):
                return self._responder(403, {})
            if nome not in ACOES:
                return self._responder(404, {})

            def rota():
                tamanho = int(self.headers.get("Content-Length") or 0)
                argumentos = json.loads(self.rfile.read(tamanho) or b"{}")
                self._responder(200, getattr(controle, nome)(**argumentos))

            self._atender(rota)

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Pedido)
    servidor.daemon_threads = True
    return servidor


def _navegador():
    bases = [os.environ.get(v) for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for relativo in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for base in bases:
            if base and os.path.isfile(os.path.join(base, relativo)):
                return os.path.join(base, relativo)
    return shutil.which("msedge") or shutil.which("chrome")


def abrir_janela(url):
    navegador = _navegador()
    if not navegador:
        webbrowser.open(url)
        return None
    # Perfil proprio (fora do %TEMP%): o processo dura enquanto a janela estiver aberta
    perfil = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                          "PaturiSmurfsTool", "janela")
    return subprocess.Popen([navegador, f"--app={url}", f"--user-data-dir={perfil}",
                             "--window-size=1180,780", "--no-first-run",
                             "--no-default-browser-check", "--disable-background-mode"])


def iniciar(app):
    controle = Controle(app)
    token = secrets.token_urlsafe(24)
    servidor = criar_servidor(controle, token)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{servidor.server_address[1]}/#{token}"
    inicio = time.monotonic()
    janela = abrir_janela(url)
    try:
        while time.monotonic() - controle.sinal < SEM_SINAL_MAX:
            time.sleep(1)
            if janela and janela.poll() is not None:
                if time.monotonic() - inicio > 8:
                    break
                janela = None   # entregou para outra instancia: vale o sinal da pagina
    except KeyboardInterrupt:
        pass
    finally:
        servidor.shutdown()
