"""Persistencia de configuracoes locais (preferencias de compra, etc.)."""
import json
import os
import sys



def caminho_local(nome):
    """Arquivo ao lado do programa. No .exe (Nuitka), __file__ aponta para uma
    pasta temporaria, entao usa o caminho do proprio executavel."""
    base = sys.argv[0] if "__compiled__" in globals() else __file__
    return os.path.join(os.path.dirname(os.path.abspath(base)), nome)


_CAMINHO = caminho_local("config.json")


def _carregar():
    try:
        with open(_CAMINHO, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _salvar(dados):
    # Grava num temporario e troca, para uma queda no meio nao apagar o arquivo
    temporario = _CAMINHO + ".tmp"
    with open(temporario, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    os.replace(temporario, _CAMINHO)


def get_funcao_preferida():
    """Retorna a funcao preferida salva (str) ou None se ainda nao definida."""
    return _carregar().get("funcao_preferida")


def set_funcao_preferida(funcao):
    """Salva a funcao preferida (string interna da LCU, ex: 'marksman')."""
    dados = _carregar()
    dados["funcao_preferida"] = funcao
    _salvar(dados)


def get_favoritos():
    """IDs dos campeoes marcados como favoritos."""
    return _carregar().get("favoritos") or []


def set_favoritos(ids):
    dados = _carregar()
    dados["favoritos"] = list(ids)
    _salvar(dados)
