"""Rotinas de automacao (compra, loot, nick, amigos, reinicio da interface)."""
import random
import threading
from collections import deque
import time

import ui
from lcu import LCU, LCUError, ux_pid
from ritmo import Ritmo, eh_limite

BE_CURRENCIES = {"IP", "lol_blue_essence"}
LOOT_KINDS = {"CURRENCY_champion": "campeao", "CURRENCY_cosmetic": "skin"}


# Funcoes de campeao: chave interna da LCU -> label exibido ao usuario
FUNCOES_CAMPEAO = {
    "marksman": "Atirador",
    "fighter":  "Lutador",
    "mage":     "Mago",
    "support":  "Suporte",
    "tank":     "Tanque",
    "assassin": "Assassino",
}


def _be_balance(wallet):
    for key in ("lol_blue_essence", "ip", "IP"):
        if key in wallet:
            return wallet[key]
    return 0


def _loot_kind(item):
    return LOOT_KINDS.get(item.get("disenchantLootName") or "")


NOMES_LOOT = {
    "MATERIAL_key": "Chave Hextec",
    "MATERIAL_key_fragment": "Fragmento de chave",
    "CHEST_generic": "Bau Hextec",
}


def _loot_label(item):
    return (item.get("itemDesc") or item.get("localizedName")
            or NOMES_LOOT.get(item.get("lootId")) or item.get("lootId", "?"))


def _champion_name(item):
    for entry in (item.get("localizations") or {}).values():
        if entry.get("name"):
            return entry["name"]
    return item.get("name") or str(item.get("itemId"))


def _champion_price(item):
    base = next(
        (p for p in item.get("prices") or [] if p.get("currency") in BE_CURRENCIES), None
    )
    if base is None:
        return None
    sale = item.get("sale") or {}
    on_sale = next(
        (p for p in sale.get("prices") or [] if p.get("currency") in BE_CURRENCIES), None
    )
    effective = on_sale or base
    return effective["cost"], base["cost"], effective["currency"]


def _erro(exc, tamanho=60):
    texto = exc.resumo if isinstance(exc, LCUError) else str(exc)
    return ui.cortar(texto, tamanho)


def _rate_limited(exc):
    # Cliente ocupado / limite de requisicoes: vale a pena esperar e tentar de novo
    return getattr(exc, "status", None) in (429, 500, 503) or "429" in str(exc)


def _com_recuperacao(acao, tentativas=6, recuo_max=60.0, contexto=None):
    """Executa acao() repetindo em caso de erro, com recuo exponencial (maior
    no rate limit). Retorna o resultado ao suceder; levanta o ultimo erro se
    estourar as tentativas. Avisa na tela antes de cada espera, para nao parecer
    que o app travou durante os recuos mais longos (podem passar de 1 minuto)."""
    falhas = 0
    while True:
        try:
            return acao()
        except LCUError as exc:
            falhas += 1
            if falhas >= tentativas:
                raise
            espera = min(recuo_max, 2 ** falhas * (3 if _rate_limited(exc) else 1)) + random.uniform(0, 1)
            rotulo = f" · {contexto}" if contexto else ""
            ui.aviso(f"Cliente ocupado, tentando de novo em {espera:.0f}s{rotulo}",
                     f"tentativa {falhas}/{tentativas - 1}")
            time.sleep(espera)


def _resolver_receita(recipe, disponivel):
    """Tenta satisfazer todos os slots da receita com o que ha disponivel.
    Retorna (ids, vezes) ou (None, None) se algum slot nao puder ser preenchido."""
    ids, vezes = [], None
    for slot in recipe["slots"]:
        qtd = max(1, slot.get("quantity", 1))
        escolhido = next((i for i in slot.get("lootIds") or [] if disponivel.get(i, 0) >= qtd), None)
        if escolhido is None:
            return None, None
        ids.append(escolhido)
        cabe = disponivel[escolhido] // qtd
        vezes = cabe if vezes is None else min(vezes, cabe)
    return ids, vezes


def plan_open(lcu):
    """Retorna (aberturas, faltando). Cada abertura usa todos os slots da receita (ex: bau + chave)."""
    loot = lcu.loot_map()
    disponivel = {lid: item.get("count", 0) for lid, item in loot.items()}
    targets, faltando = [], []
    for lid, item in loot.items():
        if disponivel.get(lid, 0) <= 0 or item.get("type") == "CURRENCY":
            continue
        try:
            recipes = lcu.recipes_for(item.get("lootName") or lid)
        except LCUError:
            continue
        # So considera receitas onde o item e o principal (primeiro slot), nunca a chave.
        # Alguns itens tem mais de uma receita de abertura (ex: com chave generica ou
        # com chave de evento); testa todas ate achar uma que da pra cumprir agora,
        # em vez de travar na primeira so porque ela exige um tipo de chave em falta.
        candidatas = [r for r in recipes if r.get("type") == "OPEN"
                      and lid in ((r.get("slots") or [{}])[0].get("lootIds") or [])]
        if not candidatas:
            continue

        resolvido = None
        for recipe in candidatas:
            ids, vezes = _resolver_receita(recipe, disponivel)
            if ids and vezes:
                resolvido = (recipe, ids, vezes)
                break

        if not resolvido:
            faltando.append((item, disponivel[lid]))
            continue
        recipe, ids, vezes = resolvido
        # Reserva os itens usados (a mesma chave nao serve para dois baus)
        for slot, usado in zip(recipe["slots"], ids):
            disponivel[usado] -= vezes * max(1, slot.get("quantity", 1))
        targets.append((item, recipe, ids, vezes))
        if disponivel[lid] > 0:
            faltando.append((item, disponivel[lid]))
    return targets, faltando


def do_open(lcu, targets, tentativas=6):
    opened = failed = 0
    for item, recipe, ids, vezes in targets:
        try:
            _com_recuperacao(lambda: lcu.craft(recipe["recipeName"], ids, repeat=vezes),
                             tentativas=tentativas, contexto=_loot_label(item))
            ui.ok(f"{vezes}x {_loot_label(item)}")
            opened += vezes
        except LCUError as exc:
            ui.falha(_loot_label(item), _erro(exc))
            failed += 1
    return opened, failed


def do_forge_keys(lcu, baus_trancados, tentativas=6):
    """Forja fragmentos de chave em chaves, apenas o necessario para abrir os
    baus que estao trancados por falta de chave (3 fragmentos = 1 chave)."""
    faltam = sum(qtd for item, qtd in baus_trancados if item.get("type") == "CHEST")
    if faltam <= 0:
        return 0
    forjadas = 0
    for lid, item in lcu.loot_map().items():
        if faltam <= 0 or item.get("count", 0) <= 0:
            continue
        if "key_fragment" not in (item.get("lootName") or lid).lower():
            continue
        try:
            recipes = lcu.recipes_for(item.get("lootName") or lid)
        except LCUError:
            continue
        recipe = next((r for r in recipes if r.get("type") == "FORGE"), None)
        if not recipe:
            continue
        por_chave = max(1, ((recipe.get("slots") or [{}])[0].get("quantity") or 1))
        vezes = min(item["count"] // por_chave, faltam)
        if vezes <= 0:
            continue
        try:
            _com_recuperacao(lambda: lcu.craft(recipe["recipeName"], [lid], repeat=vezes),
                             tentativas=tentativas, contexto="chave")
            forjadas += vezes
            faltam -= vezes
            ui.ok(f"{vezes}x chave forjada", f"de {vezes * por_chave} fragmento(s)")
        except LCUError as exc:
            ui.falha("Forjar chave", _erro(exc))
    return forjadas


def plan_disenchant(lcu, kind=None, include_unowned=False):
    owned = lcu.owned_champion_ids()
    targets, skipped = [], []
    for item in lcu.loot_map().values():
        if item.get("count", 0) <= 0:
            continue
        item_kind = _loot_kind(item)
        if kind and item_kind != kind:
            continue
        recipe = item.get("disenchantRecipeName")
        if not recipe:
            continue
        if (
            item.get("type") == "CHAMPION_RENTAL"
            and item.get("storeItemId") not in owned
            and not include_unowned
        ):
            skipped.append(item)
            continue
        targets.append((item, recipe))
    return targets, skipped


def do_disenchant(lcu, targets, tentativas=6):
    gained = failed = 0
    for item, recipe in targets:
        loot_id = item["lootId"]
        # Re-checa o loot atual: o item pode ter sido consumido por uma abertura anterior
        try:
            atual = (lcu.loot_map() or {}).get(loot_id)
        except LCUError:
            atual = None
        if not atual or atual.get("count", 0) <= 0:
            continue
        count = atual.get("count", 1)
        try:
            _com_recuperacao(lambda: lcu.craft(recipe, [loot_id], repeat=count),
                             tentativas=tentativas, contexto=_loot_label(item))
            value = (item.get("disenchantValue") or 0) * count
            ui.ok(f"{count}x {_loot_label(item)}", f"+{ui.numero(value)} EA")
            gained += value
        except LCUError as exc:
            ui.falha(_loot_label(item), _erro(exc))
            failed += 1
    return gained, failed


def plan_buy(lcu, max_cost=None, limit=None, funcao_preferida=None, apenas=None):
    owned = lcu.owned_champion_ids()
    balance = _be_balance(lcu.wallet())

    roles_por_id = {}
    if funcao_preferida:
        for champ in lcu.all_champions():
            cid = champ.get("id", -1)
            if cid > 0:
                roles_por_id[cid] = [r.lower() for r in (champ.get("roles") or [])]

    candidates = []
    for item in lcu.catalog():
        if item.get("inventoryType") != "CHAMPION" or item.get("itemId") in owned:
            continue
        if apenas is not None and item.get("itemId") not in apenas:
            continue
        priced = _champion_price(item)
        if priced:
            candidates.append((item, priced))

    if funcao_preferida:
        candidates.sort(key=lambda p: (0 if funcao_preferida in roles_por_id.get(p[0].get("itemId"), []) else 1, p[1][0]))
    else:
        candidates.sort(key=lambda p: p[1][0])

    spent, plan, fora = 0, [], []
    for item, priced in candidates:
        cost = priced[0]
        if (max_cost and cost > max_cost) or spent + cost > balance:
            fora.append(cost)
            continue
        spent += cost
        plan.append((item, priced))
        if limit and len(plan) >= limit:
            break
    return plan, spent, balance, fora


def _corpo_compra(item, cost, original, currency):
    return {
        "items": [
            {
                "itemKey": {
                    "itemId": item["itemId"],
                    "inventoryType": "CHAMPION",
                    "subInventoryType": item.get("subInventoryType") or "",
                },
                "quantity": 1,
                "source": "",
                "purchaseCurrencyInfo": {
                    "currencyType": currency,
                    "price": cost,
                    "originalPrice": original,
                    "purchasable": True,
                },
            }
        ]
    }


def _comprar(lcu, item, priced):
    lcu.post("/lol-purchase-widget/v2/purchaseItems", json=_corpo_compra(item, *priced))


def do_claim_passes(lcu):
    claimed = 0
    for event in lcu.events():
        info = event.get("eventInfo") or {}
        pendentes = info.get("unclaimedRewardCount") or 0
        if pendentes <= 0:
            continue
        nome = info.get("eventName") or event["eventId"]
        try:
            lcu.claim_event_rewards(event["eventId"])
            ui.ok(nome, f"{pendentes} recompensa(s)")
            claimed += pendentes
        except LCUError as exc:
            ui.falha(nome, _erro(exc))
    return claimed


def do_select_grants(lcu):
    # Recompensas que ficam aguardando o jogador "aceitar" (ex: bau + chave, campeao)
    selected = 0
    for grant in lcu.reward_grants():
        info, group = grant.get("info") or {}, grant.get("rewardGroup") or {}
        if info.get("status") != "PENDING_SELECTION":
            continue
        rewards = group.get("rewards") or []
        maximo = (group.get("selectionStrategyConfig") or {}).get("maxSelectionsAllowed") or len(rewards)
        escolhidas = rewards[:maximo]
        titulo = (group.get("localizations") or {}).get("title") or info.get("id")
        try:
            lcu.select_grant(info["id"], info.get("rewardGroupId") or group.get("id"),
                             [r["id"] for r in escolhidas])
            nomes = ", ".join((r.get("localizations") or {}).get("title") or r.get("itemId", "?")
                              for r in escolhidas)
            ui.ok(f"Aceito: {titulo}", nomes if nomes != titulo else "")
            selected += 1
        except LCUError as exc:
            ui.falha(titulo, _erro(exc))
    return selected


def fluxo_essencia(lcu):
    saldo_inicial = _be_balance(lcu.wallet())


    claimed = do_claim_passes(lcu)
    if claimed:
        time.sleep(3)
    selected = do_select_grants(lcu)
    if not claimed and not selected:
        ui.nada("Passes: nada para resgatar")
    elif selected:
        # Servidor precisa de tempo para processar as recompensas antes de
        # aceitar qualquer craft -- 500 ProcessPlayerLootUpdates acontece
        # quando tentamos operar no loot enquanto ele ainda esta sendo gravado.
        time.sleep(5)

    # Abre baus/capsulas em ciclos: o conteudo (fragmentos ou ate novas
    # capsulas) chega com atraso no servidor, entao repete ate nao sobrar
    # nada abrivel. Quando um bau esta trancado, tenta forjar a chave a
    # partir dos fragmentos e reabre.
    algo_aberto = False
    faltando = []
    for _ in range(6):
        aberturas, faltando = plan_open(lcu)
        if aberturas:
            do_open(lcu, aberturas, tentativas=1)
            algo_aberto = True
            time.sleep(2)
            continue
        if do_forge_keys(lcu, faltando, tentativas=1):
            algo_aberto = True
            time.sleep(2)
            continue
        break
    if faltando:
        ui.aviso("Sem chave: " + ", ".join(f"{qtd}x {_loot_label(i)}" for i, qtd in faltando))
    if not algo_aberto and not faltando:
        ui.nada("Baus: nada para abrir")

    # Aguarda o servidor consolidar o loot antes de desencantar
    if algo_aberto or selected:
        time.sleep(3)

    # Desencanta depois das aberturas, ja com os fragmentos das capsulas no loot.
    # include_unowned=True: desencanta tudo, ate fragmentos de campeoes nao obtidos.
    targets, _ = plan_disenchant(lcu, kind="campeao", include_unowned=True)
    failed = 0
    if targets:
        _, failed = do_disenchant(lcu, targets, tentativas=1)
    else:
        ui.nada("Fragmentos: nada para desencantar")

    saldo_final = _be_balance(lcu.wallet())
    ganho = saldo_final - saldo_inicial
    resumo = f"Essencia {ui.numero(saldo_inicial)} -> {ui.numero(saldo_final)} EA"
    if ganho > 0:
        resumo += f" (+{ui.numero(ganho)})"
    if failed:
        resumo += f" · {failed} falha(s)"
    ui.destaque(resumo)


def _lista_campeoes(lcu):
    """Campeoes da loja com nome, funcoes, preco e se a conta ja possui."""
    owned = lcu.owned_champion_ids()
    resumo = {c.get("id"): c for c in lcu.all_champions()}
    campeoes = []
    for item in lcu.catalog():
        if item.get("inventoryType") != "CHAMPION":
            continue
        cid = item.get("itemId")
        dados = resumo.get(cid) or {}
        priced = _champion_price(item)
        campeoes.append({
            "id": cid,
            "nome": dados.get("name") or _champion_name(item),
            "funcoes": [r.lower() for r in dados.get("roles") or []],
            "preco": priced[0] if priced else None,
            "possui": cid in owned,
        })
    return campeoes


def _meu_campeao(sessao):
    return next(
        (
            p.get("championId")
            for p in sessao.get("myTeam") or []
            if p.get("cellId") == sessao.get("localPlayerCellId")
        ),
        0,
    )


TAG_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
TENTATIVAS_NICK = 5


# Erros que indicam conflito de tag (vale tentar outra tag aleatoria).
# Qualquer outro erro e fatal: para o loop imediatamente.
_ERROS_TAG_OCUPADA = {"NAME_NOT_AVAILABLE", "NAME_CHANGE_TAKEN", "TAKEN", "ALIAS_TAKEN",
                      "NAME_TAKEN", "DUPLICATE", "ALREADY_USED"}


_ERROS_NICK = {
    "name_change_forbidden": "troca de nick nao permitida agora",
    "rate_limited": "muitas tentativas, aguarde um pouco",
    "server_error": "erro no servidor da Riot",
}


def _tag_aleatoria():
    # Tag da Riot: 3 a 5 caracteres alfanumericos
    return "".join(random.choices(TAG_CHARS, k=random.randint(3, 5)))


def _alias_falhou(resposta):
    # O endpoint pode responder 200 com erro no corpo.
    # Retorna o codigo do erro se falhou, None se sucesso. No sucesso o cliente
    # manda errorCode="no_error", que nao pode ser tratado como erro.
    if not isinstance(resposta, dict):
        return None
    codigo = str(resposta.get("errorCode") or "")
    if codigo.lower() == "no_error":
        codigo = ""
    if resposta.get("isSuccess") is False or codigo:
        return codigo or resposta.get("errorMessage") or str(resposta)
    return None


def _erro_e_tag_ocupada(codigo):
    """Retorna True somente se o erro indica que ESTA tag esta em uso por outra conta."""
    if not codigo:
        return False
    upper = codigo.upper()
    return any(p in upper for p in _ERROS_TAG_OCUPADA)


def mudar_nick(lcu, nick):
    if not 3 <= len(nick) <= 16:
        ui.falha("O nick deve ter entre 3 e 16 caracteres.")
        return

    for tentativa in range(1, TENTATIVAS_NICK + 1):
        tag = _tag_aleatoria()
        try:
            erro = _alias_falhou(lcu.save_alias(nick, tag))
        except LCUError as exc:
            # Erro HTTP fatal (ex: 403 cooldown, 400 invalido) — para imediatamente
            ui.falha(f"{nick}#{tag}", _erro(exc, 120))
            ui.destaque("Mudanca de nick nao foi realizada.")
            return
        if not erro:
            ui.ok(f"{nick}#{tag}", f"tentativa {tentativa}")
            ui.destaque(f"Novo Riot ID: {nick + '#' + tag}")
            return
        # So tenta de novo se a tag especifica estava ocupada; qualquer outro erro e fatal
        if not _erro_e_tag_ocupada(erro):
            ui.falha(f"{nick}#{tag}", _ERROS_NICK.get(erro.lower(), erro))
            ui.destaque("Mudanca de nick nao foi realizada.")
            return
        ui.aviso(f"{nick}#{tag}", f"tag em uso, tentando outra  {tentativa}/{TENTATIVAS_NICK}")

    ui.destaque(f"Todas as {TENTATIVAS_NICK} tags sorteadas estavam em uso. Tente novamente.")


def _id_amigo(amigo):
    return amigo.get("pid") or amigo["id"]


class LimpezaAmigos:
    """Remove todos os amigos em segundo plano, no ritmo que o servidor aceitar."""

    RECUO_MAX = 60.0
    FALHAS_MAX = 8              # falhas seguidas antes de desistir
    RODADAS_SEM_PROGRESSO = 4

    def __init__(self):
        self.thread = None
        self.removidos = 0
        self.restantes = None
        self.erro = None
        self.ritmo = Ritmo("amigos", inicial=1.2, minimo=0.4, maximo=20.0)

    @property
    def rodando(self):
        return self.thread is not None and self.thread.is_alive()

    def iniciar(self, amigos):
        # Foto da lista no inicio: so esses sao removidos, amigos novos ficam
        self.alvos = {_id_amigo(a) for a in amigos}
        self.removidos, self.restantes, self.erro = 0, len(self.alvos), None
        self.thread = threading.Thread(target=self._executar, daemon=True)
        self.thread.start()

    def _executar(self):
        try:
            # Sessao propria: nao divide conexao com o menu
            lcu = LCU()
        except LCUError as exc:
            self.erro = _erro(exc)
            return

        falhas = sem_progresso = 0
        anterior = None
        while True:
            try:
                atuais = lcu.friends()
            except LCUError as exc:
                falhas += 1
                if falhas >= self.FALHAS_MAX:
                    self.erro = _erro(exc)
                    return
                time.sleep(min(self.RECUO_MAX, 2 ** falhas))
                continue

            # A contagem real vem da lista, nao das respostas do cliente
            pendentes = [_id_amigo(a) for a in atuais if _id_amigo(a) in self.alvos]
            self.removidos = len(self.alvos) - len(pendentes)
            self.restantes = len(pendentes)
            if not pendentes:
                return

            # Se nenhum alvo sai da lista por varias rodadas, desiste
            sem_progresso = 0 if anterior is None or len(pendentes) < anterior else sem_progresso + 1
            if sem_progresso >= self.RODADAS_SEM_PROGRESSO:
                self.erro = f"{len(pendentes)} amigo(s) nao puderam ser removidos"
                return
            anterior = len(pendentes)

            random.shuffle(pendentes)
            for amigo_id in pendentes:
                try:
                    self.ritmo.executar(lambda: lcu.remove_friend(amigo_id))
                except LCUError as exc:
                    if exc.status != 404:   # 404: ja nao esta na lista
                        falhas += 1
                        if falhas >= self.FALHAS_MAX:
                            self.erro = _erro(exc)
                            return
                        time.sleep(min(self.RECUO_MAX, 2 ** falhas))
                        continue

                falhas = 0
                self.removidos += 1
                self.restantes = max(0, self.restantes - 1)
                self.ritmo.aguardar()

            # Pausa antes de conferir a lista real de novo
            time.sleep(random.uniform(2.0, 4.0))


class CompraCampeoes:
    """Compra os campeoes do plano em segundo plano, no ritmo que o servidor aceitar."""

    RECUO_MAX = 60.0
    FALHAS_MAX = 8              # falhas seguidas antes de desistir
    RODADAS_SEM_PROGRESSO = 4   # rodadas sem comprar nada antes de desistir
    LOTE = 10                   # a cada LOTE compras, um respiro maior
    PAUSA_LOTE = 30.0
    DEMORA_ALTA = 2.0           # resposta mais lenta que isso = cliente sobrecarregado
    ESPERAS_RECUSA = (60, 120, 240, 300, 300)   # recusas seguidas; depois desiste

    def __init__(self):
        self.thread = None
        self._parar = threading.Event()
        self.comprados = 0
        self.total = 0
        self.gasto = 0
        self.erro = None
        self.ritmo = Ritmo("compra", inicial=6.0, minimo=5.0, maximo=30.0)

    @property
    def rodando(self):
        return self.thread is not None and self.thread.is_alive()

    def parar(self):
        self._parar.set()

    def iniciar(self, plan):
        # Plano fixo tirado no inicio: so esses campeoes sao comprados
        self.plan = list(plan)
        self.comprados, self.total, self.gasto, self.erro = 0, len(self.plan), 0, None
        self._parar = threading.Event()
        self.thread = threading.Thread(target=self._executar, daemon=True)
        self.thread.start()

    def _pausar(self, segundos):
        self.ritmo.pausa_ate = time.monotonic() + segundos
        self._parar.wait(segundos)
        self.ritmo.pausa_ate = 0.0

    def _executar(self):
        try:
            # Sessao propria: nao divide conexao com o menu
            lcu = LCU()
        except LCUError as exc:
            self.erro = _erro(exc)
            return

        parar = self._parar
        falhas = recusas = sem_progresso = 0
        anterior = None
        while not parar.is_set():
            # A verdade vem da lista real de campeoes possuidos
            try:
                possuidos = lcu.owned_champion_ids()
            except LCUError as exc:
                falhas += 1
                if falhas >= self.FALHAS_MAX:
                    self.erro = _erro(exc)
                    return
                parar.wait(min(self.RECUO_MAX, 2 ** falhas * (3 if _rate_limited(exc) else 1)))
                continue

            pendentes = [(item, priced) for item, priced in self.plan
                         if item["itemId"] not in possuidos]
            self.comprados = self.total - len(pendentes)
            self.gasto = sum(priced[0] for item, priced in self.plan if item["itemId"] in possuidos)
            if not pendentes:
                return

            # Se nenhuma compra sai da lista por varias rodadas, desiste
            sem_progresso = 0 if anterior is None or len(pendentes) < anterior else sem_progresso + 1
            if sem_progresso >= self.RODADAS_SEM_PROGRESSO:
                self.erro = f"{len(pendentes)} campeao(oes) nao puderam ser comprados"
                return
            anterior = len(pendentes)

            enviados = set()
            fila = deque(pendentes)
            while fila and not parar.is_set():
                item, priced = fila.popleft()
                inicio = time.monotonic()
                try:
                    _comprar(lcu, item, priced)
                except LCUError as exc:
                    if eh_limite(exc):
                        # O servidor fechou a torneira: insistir so trava o cliente
                        recusas += 1
                        if recusas > len(self.ESPERAS_RECUSA):
                            self.ritmo.registrar(exc, None)
                            self.erro = "o servidor segue recusando compras, tente mais tarde"
                            return
                        espera = max(self.ESPERAS_RECUSA[recusas - 1], exc.retry_after or 0)
                        self.ritmo.limite()
                        self.ritmo.registrar(exc, espera)
                        fila.append((item, priced))     # a recusa pode ser so deste: tenta outro
                        self._pausar(espera)
                        continue
                    falhas += 1
                    self.ritmo.registrar(exc, None)
                    if falhas >= self.FALHAS_MAX:
                        self.erro = _erro(exc)
                        return
                    parar.wait(min(self.RECUO_MAX, 2 ** falhas))
                    continue

                demora = time.monotonic() - inicio
                falhas = recusas = 0
                enviados.add(item["itemId"])
                self.comprados += 1
                self.gasto += priced[0]
                self.ritmo.sucesso()
                self.ritmo.anotar(f"ok demora={demora:.1f}s intervalo={self.ritmo.intervalo:.1f}")
                if fila:
                    pausa = self.ritmo.intervalo * random.uniform(1.0, 1.25)
                    if self.comprados % self.LOTE == 0:
                        pausa += self.PAUSA_LOTE        # respiro para o cliente
                    if demora > self.DEMORA_ALTA:
                        pausa += 5 * demora             # cliente engasgando: alivia
                    parar.wait(pausa)

            self._confirmar(lcu, enviados)

    def _confirmar(self, lcu, enviados):
        # A posse demora a atualizar: espera antes de reconferir, para nao
        # recomprar o que ja foi aceito
        for _ in range(6):
            if self._parar.wait(5):
                return
            try:
                if enviados <= lcu.owned_champion_ids():
                    return
            except LCUError:
                pass


class MonitorSolicitacoes:
    """Deleta solicitações de amizade automaticamente em background."""

    PAUSA = (2.0, 4.0)
    PAUSA_LOTE = (15.0, 25.0)
    LOTE = 10
    RECUO_MAX = 60.0
    FALHAS_MAX = 5

    def __init__(self):
        self.thread = None
        self.deletadas = 0
        self.erro = None
        self._parar = threading.Event()

    @property
    def rodando(self):
        return self.thread is not None and self.thread.is_alive()

    def parar(self):
        self._parar.set()

    def iniciar(self):
        self.deletadas, self.erro = 0, None
        self._parar = threading.Event()
        self.thread = threading.Thread(target=self._executar, daemon=True)
        self.thread.start()

    def _executar(self):
        try:
            lcu = LCU()
        except LCUError as exc:
            self.erro = _erro(exc)
            return

        parar = self._parar
        falhas = 0
        while not parar.is_set():
            try:
                solicitacoes = lcu.friend_requests()

                for req in solicitacoes:
                    if parar.is_set():
                        return
                    puuid = req.get("puuid")
                    if not puuid:
                        continue

                    try:
                        lcu.decline_friend_request(puuid)
                        self.deletadas += 1
                        parar.wait(random.uniform(*self.PAUSA))

                        if self.deletadas % self.LOTE == 0:
                            parar.wait(random.uniform(*self.PAUSA_LOTE))
                    except LCUError as decline_exc:
                        falhas += 1
                        if falhas >= self.FALHAS_MAX:
                            self.erro = _erro(decline_exc)
                            return
                        raise

                falhas = 0
                parar.wait(random.uniform(2.0, 5.0))

            except LCUError as exc:
                falhas += 1
                if falhas >= self.FALHAS_MAX:
                    self.erro = _erro(exc)
                    return
                parar.wait(min(self.RECUO_MAX, 2 ** falhas))


limpeza_amigos = LimpezaAmigos()
compra_campeoes = CompraCampeoes()
monitor_solicitacoes = MonitorSolicitacoes()
ESPERA_UX = 60  # segundos


def fluxo_reiniciar_ux(lcu):
    pid_antes = ux_pid()
    try:
        lcu.restart_ux()
    except LCUError as exc:
        ui.falha("O cliente recusou o reinicio", _erro(exc))
        return

    # Espera a interface voltar (novo processo) e a API responder de novo
    inicio, passo = time.monotonic(), 0
    while time.monotonic() - inicio < ESPERA_UX:
        passo += 1
        time.sleep(0.25)
        if passo % 4:
            continue
        pid = ux_pid()
        if not pid or pid == pid_antes:
            continue
        try:
            lcu.summoner()
        except LCUError:
            try:
                lcu.reconnect()
            except LCUError:
                pass
            continue
        ui.ok("Interface reiniciada", f"{time.monotonic() - inicio:.0f}s")
        return

    ui.aviso("Comando enviado, mas a interface ainda nao voltou",
             "aguarde mais um pouco antes de usar o menu")
