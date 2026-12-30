"""Limpeza de logs, caches e temporarios do Riot Client, League e VALORANT.

Perfis: "extended" (pastas da Riot) e "aggressive" (tambem os temporarios do
Windows e o cache do navegador). Todo caminho passa por uma allowlist.
"""

import ctypes
import fnmatch
import os
import re
import shutil
import subprocess

try:
    import winreg
except ImportError:
    winreg = None  # permite importar o modulo fora do Windows, so para leitura de codigo.


PROCESS_NAMES = {
    "LeagueClient", "LeagueClientUx", "LeagueClientUxRender", "LeagueCrashHandler",
    "RiotClientCrashHandler", "RiotClientServices", "RiotClientUx", "RiotClientUxRender",
    "vgc", "vgtray", "vgm", "VALORANT-Win64-Shipping", "Lion-Win64-Shipping",
}

ALLOWED_LEAF_NAMES = {
    "blob_storage", "cache", "cache_data", "code cache", "cookies", "crashes", "crashdumps",
    "dawncache", "gpucache", "httpcache", "logs", "service worker", "session storage",
    "shadercache", "shaders", "temp", "tempstate", "webcache", "saved", "deriveddatacache",
}

ALLOWED_REGEX = re.compile(
    r"(?i)(^|\\)(blob_storage|cache(_data)?|code cache|cookies|crashes?|dawncache|"
    r"deriveddatacache|gpucache|httpcache|logs|saved|service worker|session storage|"
    r"shadercache|shaders|temp(state)?|webcache)(\\|$)"
)

# Sem isto, cada tasklist/taskkill pisca um console quando o app roda em janela
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)

TEMP_REGEX = re.compile(r"(?i)(league|leagueclient|riot|riotclient|lcu|rcu|vanguard|valorant|vgc|vgk|vgm|vgtray)")


def expand(path):
    return os.path.expandvars(path)


# ---------------------------------------------------------------------------
# Deteccao de instalacao
# ---------------------------------------------------------------------------

def get_install_roots():
    """Descobre pastas de instalacao do League via caminhos padrao, drives
    alternativos e arquivos de configuracao da Riot (machine.cfg, RiotClientInstalls.json)."""
    roots = set()

    standard_paths = [
        r"C:\Riot Games\League of Legends",
        r"C:\Program Files\Riot Games\League of Legends",
        r"C:\Program Files (x86)\Riot Games\League of Legends",
        expand(r"%LOCALAPPDATA%\Riot Games\League of Legends"),
        expand(r"%LOCALAPPDATA%\Programs\League of Legends"),
    ]
    for path in standard_paths:
        if os.path.isdir(path):
            roots.add(os.path.abspath(path))

    for drive in ("D", "E"):
        path = f"{drive}:\\Riot Games\\League of Legends"
        if os.path.isdir(path):
            roots.add(os.path.abspath(path))

    machine_cfg = expand(r"%PROGRAMDATA%\Riot Games\machine.cfg")
    if os.path.isfile(machine_cfg):
        try:
            with open(machine_cfg, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            for match in re.finditer(r"(?im)^\s*install[_ ]?root\s*=\s*(.+)$", text):
                path = match.group(1).strip().strip('"')
                if os.path.isdir(path):
                    roots.add(os.path.abspath(path))
        except OSError:
            pass

    installs_json = expand(r"%PROGRAMDATA%\Riot Games\RiotClientInstalls.json")
    if os.path.isfile(installs_json):
        try:
            with open(installs_json, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            for match in re.finditer(r'[A-Za-z]:\\\\[^"]*League of Legends', text, re.IGNORECASE):
                path = match.group(0).replace("\\\\", "\\")
                if os.path.isdir(path):
                    roots.add(os.path.abspath(path))
        except OSError:
            pass

    return sorted(roots, key=str.lower)


def list_running_processes():
    """Retorna os processos Riot/League/Vanguard/VALORANT em execucao, como (pid, nome)."""
    found = []
    try:
        output = subprocess.check_output(
            ["tasklist", "/fo", "csv", "/nh"], text=True, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, creationflags=SEM_JANELA,
        )
    except (OSError, subprocess.CalledProcessError):
        return found

    for line in output.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2:
            continue
        name, pid = parts[0], parts[1]
        base_name = name[:-4] if name.lower().endswith(".exe") else name
        if base_name in PROCESS_NAMES:
            try:
                found.append((int(pid), base_name))
            except ValueError:
                continue
    return found


def close_tracked_processes():
    """Encerra (taskkill /F) todos os processos conhecidos do Riot/League em execucao."""
    messages = []
    for pid, name in list_running_processes():
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, creationflags=SEM_JANELA,
            )
            messages.append(f"Processo encerrado: {name} (PID {pid})")
        except (OSError, subprocess.CalledProcessError):
            messages.append(f"Nao foi possivel encerrar: {name} (PID {pid})")
    return messages


# ---------------------------------------------------------------------------
# Montagem da lista de itens
# ---------------------------------------------------------------------------

class CleanupEntry:
    __slots__ = ("path", "item_type", "reason", "size_bytes")

    def __init__(self, path, item_type, reason, size_bytes):
        self.path = path
        self.item_type = item_type
        self.reason = reason
        self.size_bytes = size_bytes


def get_directory_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def create_entry(path, reason, temp_relaxed=False):
    """Valida um caminho contra a allowlist antes de aceita-lo como candidato a remocao."""
    if not path or not os.path.exists(path):
        return None

    full_path = os.path.abspath(path)
    leaf_name = os.path.basename(full_path.rstrip(os.sep)).lower()

    allowed_by_name = leaf_name in ALLOWED_LEAF_NAMES
    allowed_by_regex = bool(ALLOWED_REGEX.search(full_path))
    allowed_by_temp = temp_relaxed and (
        os.path.isdir(full_path) or bool(TEMP_REGEX.search(os.path.basename(full_path)))
    )

    if not (allowed_by_name or allowed_by_regex or allowed_by_temp):
        return None

    is_dir = os.path.isdir(full_path)
    size = get_directory_size(full_path) if is_dir else os.path.getsize(full_path)
    return CleanupEntry(full_path, "Directory" if is_dir else "File", reason, size)


def add_entry(entries, path, reason, temp_relaxed=False):
    entry = create_entry(path, reason, temp_relaxed)
    if entry:
        entries.append(entry)


def add_direct_entry(entries, path, reason):
    """Adiciona sem passar pela allowlist - so para caminhos explicitamente conhecidos."""
    if not path or not os.path.exists(path):
        return
    full_path = os.path.abspath(path)
    is_dir = os.path.isdir(full_path)
    size = get_directory_size(full_path) if is_dir else os.path.getsize(full_path)
    entries.append(CleanupEntry(full_path, "Directory" if is_dir else "File", reason, size))


def add_pattern_entries(entries, root, pattern, reason):
    if not os.path.isdir(root):
        return
    try:
        for name in os.listdir(root):
            if fnmatch.fnmatch(name, pattern):
                full_path = os.path.join(root, name)
                if os.path.isfile(full_path):
                    entries.append(CleanupEntry(os.path.abspath(full_path), "File", reason, os.path.getsize(full_path)))
    except OSError:
        pass


def add_temp_entries(entries, root, reason, include_all):
    """Varre uma pasta temp. Em modo relaxado, so inclui nomes relacionados a Riot/League;
    em modo Aggressive (include_all), inclui tudo."""
    if not os.path.isdir(root):
        return
    try:
        for name in os.listdir(root):
            if include_all or TEMP_REGEX.search(name):
                add_entry(entries, os.path.join(root, name), reason, temp_relaxed=True)
    except OSError:
        pass


def get_entries(mode, include_user_temp, include_windows_temp):
    entries = []

    # --- Nivel 1 (Safe): dentro de cada instalacao do League ---
    for install_root in get_install_roots():
        add_entry(entries, os.path.join(install_root, "Logs"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Cookies"), "League install cookies")
        add_entry(entries, os.path.join(install_root, "Saved", "webcache"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Saved", "webcache", "Cache"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Saved", "webcache", "Code Cache"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Saved", "webcache", "GPUCache"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Saved", "webcache", "blob_storage"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Saved", "webcache", "Service Worker"), "League install cache/logs")
        add_entry(entries, os.path.join(install_root, "Game", "Logs"), "League game logs")
        add_entry(entries, os.path.join(install_root, "Game", "DATA", "FINAL", "Shaders"), "League install cache/logs")
        add_pattern_entries(entries, os.path.join(install_root, "Config"), "*.tmp", "League config temporary files")
        add_pattern_entries(entries, os.path.join(install_root, "Config"), "*.log", "League config log files")
        add_pattern_entries(entries, install_root, "*.log", "League root log files")

    # --- Nivel 1 (Safe): pastas padrao do Riot Client / League / Vanguard em AppData ---
    standard_cache_paths = [
        r"%LOCALAPPDATA%\Riot Games\League of Legends\Logs",
        r"%LOCALAPPDATA%\Riot Games\League of Legends\HttpCache",
        r"%LOCALAPPDATA%\Riot Games\League of Legends\GPUCache",
        r"%LOCALAPPDATA%\Riot Games\League of Legends\Code Cache",
        r"%LOCALAPPDATA%\Riot Games\League of Legends\DawnCache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Logs",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\HttpCache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Crashes",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Cache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Data\Cache",
        r"%APPDATA%\Riot Games\Riot Client\Data\Cache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Code Cache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\DawnCache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\GPUCache",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Service Worker",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\Session Storage",
        r"%LOCALAPPDATA%\Riot Games\Riot Client\blob_storage",
    ]
    for path in standard_cache_paths:
        add_entry(entries, expand(path), "Riot client cache/logs")

    vanguard_log_paths = [
        r"C:\Program Files\Riot Vanguard\Logs",
        r"%PROGRAMDATA%\Riot Games\Metadata\valorant.live",
    ]
    for path in vanguard_log_paths:
        add_entry(entries, expand(path), "Vanguard logs/metadata")

    # --- Nivel 2 (Extended) ---
    if mode != "safe":
        extended_paths = [
            r"%LOCALAPPDATA%\Riot Games\League of Legends\Crashes",
            r"%LOCALAPPDATA%\Riot Games\League of Legends\Service Worker",
            r"%LOCALAPPDATA%\Riot Games\League of Legends\Session Storage",
            r"%LOCALAPPDATA%\Riot Games\League of Legends\blob_storage",
            r"%LOCALAPPDATA%\Riot Games\Metadata",
            r"%LOCALAPPDATA%\VALORANT\Saved\Logs",
            r"%LOCALAPPDATA%\VALORANT\Saved\Crashes",
            r"%LOCALAPPDATA%\VALORANT\Saved\webcache",
        ]
        for path in extended_paths:
            add_entry(entries, expand(path), "Extended Riot/League cleanup")

        add_direct_entry(entries, expand(r"%APPDATA%\riot-client-ux"), "Extended Riot Client UX cache")
        add_direct_entry(entries, expand(r"%LOCALAPPDATA%\Lion"), "Extended TFT client cache")
        add_pattern_entries(entries, expand(r"%PROGRAMDATA%\Riot Games"), "machine.cfg", "Extended Riot machine config")

    # --- Nivel 3 (Aggressive) ---
    if mode == "aggressive":
        for path in (r"%LOCALAPPDATA%\Riot Games", r"%APPDATA%\Riot Games"):
            add_direct_entry(entries, expand(path), "Aggressive Riot root cleanup")

        aggressive_paths = [
            r"%PROGRAMDATA%\Riot Games\Metadata",
            r"%PROGRAMDATA%\Riot Games\Temp",
            r"%LOCALAPPDATA%\Temp\Riot Games",
            r"%LOCALAPPDATA%\VALORANT\Saved\Config",
            r"%LOCALAPPDATA%\VALORANT\Saved\DerivedDataCache",
            r"%LOCALAPPDATA%\Temp\VALORANT",
            r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Cache",
            r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Cache",
        ]
        for path in aggressive_paths:
            add_entry(entries, expand(path), "Aggressive Riot cleanup")

    if include_user_temp:
        import tempfile
        reason = "User temp files (full cleanup)" if mode == "aggressive" else "User temp files related to Riot/League"
        add_temp_entries(entries, tempfile.gettempdir(), reason, include_all=(mode == "aggressive"))

    if include_windows_temp:
        reason = "Windows temp files (full cleanup)" if mode == "aggressive" else "Windows temp files related to Riot/League"
        windows_dir = os.environ.get("SystemRoot", r"C:\Windows")
        add_temp_entries(entries, os.path.join(windows_dir, "Temp"), reason, include_all=(mode == "aggressive"))

    # Deduplica por caminho e remove entradas ja cobertas por um pai mais acima na lista.
    by_path = {}
    for entry in entries:
        by_path.setdefault(entry.path.lower(), entry)
    unique_sorted = sorted(by_path.values(), key=lambda e: e.path.lower())

    result = []
    for entry in unique_sorted:
        covered = any(entry.path.lower().startswith(kept.path.lower() + os.sep) for kept in result)
        if not covered:
            result.append(entry)
    return result


# ---------------------------------------------------------------------------
# Execucao
# ---------------------------------------------------------------------------

def is_administrator():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def run_disk_cleanup():
    """Modo Aggressive: dispara a limpeza de disco nativa do Windows (cleanmgr /sagerun)."""
    messages = []
    if not is_administrator():
        messages.append("Modo pesado: sem privilegios de administrador. Algumas acoes amplas podem falhar ou ficar parciais.")
    try:
        subprocess.run(["cleanmgr.exe", "/sagerun:1"], timeout=30, check=False)
        messages.append("Modo pesado: limpeza de disco do Windows executada via cleanmgr.")
    except Exception as ex:
        messages.append(f"Modo pesado: falha ao executar cleanmgr - {ex}")
    return messages


def format_bytes(size):
    for unit, factor in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if size >= factor:
            return f"{size / factor:.2f} {unit}"
    return f"{size} B"


def execute_cleanup(mode, close_processes, include_user_temp, include_windows_temp, remove):
    messages = ["Etapa 1/5 - Verificando processos do Riot/League."]

    running = list_running_processes()
    if running:
        if not close_processes:
            raise RuntimeError(
                "Feche os processos do Riot/League antes de continuar, ou autorize o fechamento automatico."
            )
        messages.extend(close_tracked_processes())
        import time
        time.sleep(3)

    messages.append("Etapa 2/5 - Montando lista de caches, logs e temporarios.")
    entries = get_entries(mode, include_user_temp, include_windows_temp)
    total_bytes = sum(e.size_bytes for e in entries)

    removed_count = 0
    freed_bytes = 0

    if remove:
        messages.append("Etapa 3/5 - Removendo itens encontrados.")
        for entry in entries:
            try:
                if os.path.isdir(entry.path):
                    shutil.rmtree(entry.path)
                elif os.path.isfile(entry.path):
                    os.remove(entry.path)
                else:
                    continue
                removed_count += 1
                freed_bytes += entry.size_bytes
                messages.append(f"Removido: {entry.path}")
            except OSError as ex:
                messages.append(f"Falha ao remover {entry.path} - {ex}")

        if mode == "aggressive":
            messages.append("Etapa 4/5 - Executando acoes extras do modo pesado.")
            messages.extend(run_disk_cleanup())

        messages.append("Etapa 5/5 - Atualizando relatorio final.")

    return {
        "mode": mode,
        "entries": entries,
        "total_bytes": total_bytes,
        "removed_count": removed_count,
        "freed_bytes": freed_bytes,
        "messages": messages,
    }
