"""Cliente passivo da League Client API (LCU) para coaching de Champ Select.

Lê apenas o arquivo local `lockfile` criado pelo cliente oficial do League of Legends
e consulta `/lol-champ-select/v1/session` localmente. Zero leitura de memória RAM!
"""

from __future__ import annotations

import base64
import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ddragon import DataDragonClient

DEFAULT_LOL_DIRS = (
    Path("C:/Riot Games/League of Legends"),
    Path("D:/Riot Games/League of Legends"),
    Path("E:/Riot Games/League of Legends"),
    Path("C:/Program Files/Riot Games/League of Legends"),
)

LCU_POSITION_MAP = {
    "middle": "MID",
    "top": "TOP",
    "jungle": "JUNGLE",
    "bottom": "ADC",
    "utility": "SUP",
}


@dataclass(frozen=True)
class LockfileInfo:
    port: int
    password: str
    protocol: str = "https"


@dataclass(frozen=True)
class DraftSlot:
    cell_id: int
    position: str
    champion_id: int
    champion_name: str
    is_me: bool = False


@dataclass(frozen=True)
class DraftSnapshot:
    phase: str
    my_role: str
    my_champion: str
    my_champion_id: int
    allies: tuple[DraftSlot, ...]
    enemies: tuple[DraftSlot, ...]
    bans: tuple[str, ...]

    @property
    def signature(self) -> str:
        """Assinatura compacta do estado dos picks para detectar mudanças reais no draft."""
        a = ",".join(f"{s.position}:{s.champion_id}" for s in self.allies)
        e = ",".join(f"{s.position}:{s.champion_id}" for s in self.enemies)
        return f"{self.phase}|{self.my_champion_id}|{a}|{e}"

    @property
    def enemy_picks_count(self) -> int:
        return sum(1 for e in self.enemies if e.champion_id > 0)

    def to_prompt_context(self) -> str:
        allies_str = ", ".join(
            f"{s.champion_name or 'indefinido'}({s.position or '?'})" for s in self.allies
        ) or "nenhum ainda"
        enemies_str = ", ".join(
            f"{s.champion_name or 'indefinido'}({s.position or '?'})" for s in self.enemies
        ) or "nenhum ainda"
        bans_str = ", ".join(b for b in self.bans if b) or "nenhum"
        return (
            f"CHAMP SELECT (Fase: {self.phase})\n"
            f"Sua rota NESTA partida: {self.my_role}{'' if self.my_role == 'MID' else ' (NÃO é Mid: fale só dessa rota)'} | Seu pick/hover: {self.my_champion or 'ainda escolhendo'}\n"
            f"Time aliado: {allies_str}\n"
            f"Time inimigo: {enemies_str}\n"
            f"Banimentos: {bans_str}"
        )


def parse_lockfile_content(content: str) -> LockfileInfo | None:
    """Faz parse da linha `LeagueClient:PID:PORT:PASSWORD:https`."""
    parts = content.strip().split(":")
    if len(parts) < 5:
        return None
    try:
        port = int(parts[2])
    except ValueError:
        return None
    password = parts[3].strip()
    protocol = parts[4].strip() or "https"
    if port <= 0 or not password:
        return None
    return LockfileInfo(port=port, password=password, protocol=protocol)


def find_lockfile(custom_dir: str = "") -> Path | None:
    candidates: list[Path] = []
    if custom_dir:
        p = Path(custom_dir)
        candidates.append(p if p.name.lower() == "lockfile" else p / "lockfile")
    for base in DEFAULT_LOL_DIRS:
        candidates.append(base / "lockfile")
    for path in candidates:
        try:
            if path.exists() and path.is_file():
                return path
        except OSError:
            continue
    return None


def parse_champ_select_session(
    payload: dict[str, Any],
    ddragon: DataDragonClient,
    default_role: str = "MID",
) -> DraftSnapshot | None:
    """Converte JSON de `/lol-champ-select/v1/session` em DraftSnapshot."""
    my_team_raw = payload.get("myTeam")
    if not isinstance(my_team_raw, list) or not my_team_raw:
        return None

    local_cell = int(payload.get("localPlayerCellId", -1))
    timer = payload.get("timer") or {}
    phase = str(timer.get("phase", "PLANNING") or "PLANNING").upper()

    def _slot(raw: dict[str, Any]) -> DraftSlot:
        cid = int(raw.get("championId") or raw.get("championPickIntent") or 0)
        pos_raw = str(raw.get("assignedPosition", "") or "").lower()
        pos = LCU_POSITION_MAP.get(pos_raw, "")
        cell = int(raw.get("cellId", -1))
        name = ddragon.champion_name_by_id(cid) if cid > 0 else ""
        return DraftSlot(
            cell_id=cell,
            position=pos,
            champion_id=cid,
            champion_name=name,
            is_me=(cell == local_cell),
        )

    allies = tuple(_slot(p) for p in my_team_raw)
    enemies = tuple(_slot(p) for p in (payload.get("theirTeam") or []))

    me = next((s for s in allies if s.is_me), allies[0])
    my_role = me.position or default_role

    bans_raw = payload.get("bans") or {}
    ban_ids: list[int] = []
    for key in ("myTeamBans", "theirTeamBans"):
        for bid in bans_raw.get(key) or []:
            try:
                bid_int = int(bid)
                if bid_int > 0:
                    ban_ids.append(bid_int)
            except (TypeError, ValueError):
                pass
    ban_names = tuple(ddragon.champion_name_by_id(bid) for bid in ban_ids)

    return DraftSnapshot(
        phase=phase,
        my_role=my_role,
        my_champion=me.champion_name,
        my_champion_id=me.champion_id,
        allies=allies,
        enemies=enemies,
        bans=ban_names,
    )


class LCUClient:
    """Consulta somente-leitura ao cliente local do LoL durante o Champ Select."""

    def __init__(self, ddragon: DataDragonClient, custom_install_dir: str = "", timeout_s: float = 1.0) -> None:
        self.ddragon = ddragon
        self.custom_install_dir = custom_install_dir
        self.timeout_s = timeout_s
        self._ssl_ctx = ssl._create_unverified_context()

    def read_lockfile(self) -> LockfileInfo | None:
        path = find_lockfile(self.custom_install_dir)
        if path is None:
            return None
        try:
            return parse_lockfile_content(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            return None

    def fetch_champ_select(self, default_role: str = "MID") -> DraftSnapshot | None:
        info = self.read_lockfile()
        if info is None:
            return None
        token = base64.b64encode(f"riot:{info.password}".encode("utf-8")).decode("ascii")
        url = f"{info.protocol}://127.0.0.1:{info.port}/lol-champ-select/v1/session"
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s, context=self._ssl_ctx) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
                return parse_champ_select_session(data, ddragon=self.ddragon, default_role=default_role)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None
