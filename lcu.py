import base64
import re

import psutil
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

PROCESS_NAME = "LeagueClientUx.exe"


class LCUError(RuntimeError):
    def __init__(self, texto, status=None, mensagem=None, corpo=None, retry_after=None):
        super().__init__(texto)
        self.status = status
        self.corpo = corpo
        self.retry_after = retry_after
        self.mensagem = mensagem or texto

    @property
    def resumo(self):
        # Versao curta para a interface (ex: "500 falha interna")
        return f"{self.status} {self.mensagem}" if self.status else self.mensagem


def _mensagem_erro(response):
    try:
        corpo = response.json()
    except ValueError:
        return response.text.strip()[:120] or response.reason
    if isinstance(corpo, dict):
        return corpo.get("message") or corpo.get("errorCode") or response.reason
    return response.reason


def _retry_after(response):
    try:
        return float(response.headers.get("Retry-After"))
    except (TypeError, ValueError):
        return None


def ux_pid():
    for proc in psutil.process_iter(["name"]):
        if proc.info["name"] == PROCESS_NAME:
            return proc.pid
    return None


def _find_client():
    for proc in psutil.process_iter(["name", "cmdline"]):
        if proc.info["name"] != PROCESS_NAME:
            continue
        cmdline = " ".join(proc.info["cmdline"] or [])
        port = re.search(r"--app-port=(\d+)", cmdline)
        token = re.search(r"--remoting-auth-token=([\w-]+)", cmdline)
        if port and token:
            return int(port.group(1)), token.group(1)
    raise LCUError(
        "Cliente do LoL nao encontrado. Abra o League e faca login antes de rodar."
    )


class LCU:
    def __init__(self):
        self.port, token = _find_client()
        self.base = f"https://127.0.0.1:{self.port}"
        self.session = requests.Session()
        self.session.verify = False
        auth = base64.b64encode(f"riot:{token}".encode()).decode()
        self.session.headers.update(
            {"Authorization": f"Basic {auth}", "Accept": "application/json"}
        )

    def request(self, method, path, **kwargs):
        try:
            response = self.session.request(method, self.base + path, timeout=15, **kwargs)
        except requests.RequestException as exc:
            raise LCUError(f"{method} {path} -> sem resposta do cliente: {exc}",
                           mensagem="cliente nao respondeu") from exc
        if not response.ok:
            raise LCUError(f"{method} {path} -> {response.status_code}: {response.text[:300]}",
                           status=response.status_code, mensagem=_mensagem_erro(response),
                           corpo=response.text[:500], retry_after=_retry_after(response))
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, json=None):
        return self.request("POST", path, json=json)

    def reconnect(self):
        self.__init__()

    def restart_ux(self):
        return self.post("/riotclient/kill-and-restart-ux")

    def summoner(self):
        return self.get("/lol-summoner/v1/current-summoner")

    def save_alias(self, game_name, tag_line):
        return self.post(
            "/lol-summoner/v1/save-alias",
            json={"gameName": game_name, "tagLine": tag_line},
        )

    def wallet(self):
        return self.get('/lol-inventory/v1/wallet?currencyTypes=["lol_blue_essence","RP"]')

    def loot_map(self):
        return self.get("/lol-loot/v1/player-loot-map") or {}

    def owned_champion_ids(self):
        champs = self.get("/lol-champions/v1/owned-champions-minimal") or []
        return {c["id"] for c in champs}

    def catalog(self):
        return self.get("/lol-store/v1/catalog") or []

    def all_champions(self):
        return self.get("/lol-game-data/assets/v1/champion-summary.json") or []

    def champ_select(self):
        try:
            return self.get("/lol-champ-select/v1/session")
        except LCUError:
            return None

    def bench_swap(self, champion_id):
        return self.post(f"/lol-champ-select/v1/session/bench/swap/{champion_id}")

    def friends(self):
        return self.get("/lol-chat/v1/friends") or []

    def remove_friend(self, friend_id):
        return self.request("DELETE", f"/lol-chat/v1/friends/{friend_id}")

    def friend_requests(self):
        return self.get("/lol-chat/v2/friend-requests") or []

    def decline_friend_request(self, puuid):
        return self.request("DELETE", f"/lol-chat/v2/friend-requests/{puuid}")

    def events(self):
        return self.get("/lol-event-hub/v1/events") or []

    def claim_event_rewards(self, event_id):
        return self.post(f"/lol-event-hub/v1/events/{event_id}/reward-track/claim-all")

    def reward_grants(self):
        return self.get("/lol-rewards/v1/grants") or []

    def select_grant(self, grant_id, reward_group_id, selections):
        return self.post(
            f"/lol-rewards/v1/grants/{grant_id}/select",
            json={
                "grantId": grant_id,
                "rewardGroupId": reward_group_id,
                "selections": selections,
            },
        )

    def recipes_for(self, loot_name):
        return self.get(f"/lol-loot/v1/recipes/initial-item/{loot_name}") or []

    def craft(self, recipe, loot_ids, repeat=1):
        return self.post(
            f"/lol-loot/v1/recipes/{recipe}/craft?repeat={repeat}", json=loot_ids
        )
