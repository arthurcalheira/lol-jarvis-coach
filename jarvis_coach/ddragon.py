"""Cliente leve com cache local para o Data Dragon oficial da Riot Games (PT-BR + EN).

Evita reinventar tabelas manuais que desatualizam a cada patch:
1. Carrega TODOS os campeões do patch atual (`pt_BR/champion.json`): mapeia ID do Champ Select,
   nome em português ("Bardo", "Nunu e Willump") e chave oficial ("Bard", "Nunu", "MonkeyKing"),
   além de alcance de ataque (`attackrange`), tags e perfil AD/AP automático.
2. Carrega TODOS os itens do patch atual (`pt_BR/item.json`): preços exatos, receitas (`into`/`from`)
   e estatísticas para calcular o ouro exato que falta pro próximo item do jogador.
3. Baixa e cacheia em disco apenas os 5 retratos dos campeões inimigos da partida atual para o
   rastreador local do minimapa (2 FPS, ~15 KB no total).
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PIL import Image

VERSIONS_URL = "https://ddragon.leagueoflegends.com/api/versions.json"
CHAMPIONS_URL_TMPL = "https://ddragon.leagueoflegends.com/cdn/{version}/data/pt_BR/champion.json"
CHAMPIONS_EN_URL_TMPL = "https://ddragon.leagueoflegends.com/cdn/{version}/data/en_US/champion.json"
MAP_URL_TMPL = "https://ddragon.leagueoflegends.com/cdn/{version}/img/map/map11.png"
ITEMS_EN_URL_TMPL = "https://ddragon.leagueoflegends.com/cdn/{version}/data/en_US/item.json"
ITEMS_URL_TMPL = "https://ddragon.leagueoflegends.com/cdn/{version}/data/pt_BR/item.json"
ICON_URL_TMPL = "https://ddragon.leagueoflegends.com/cdn/{version}/img/champion/{key}.png"

# Apelidos especiais onde o nome exibido em PT-BR ou EN difere da chave de arquivo no Data Dragon
SPECIAL_NAME_TO_KEY: dict[str, str] = {
    "wukong": "MonkeyKing",
    "monkeyking": "MonkeyKing",
    "nunuwillump": "Nunu",
    "nunuewillump": "Nunu",
    "nunu": "Nunu",
    "bardo": "Bard",
    "renataglasc": "Renata",
    "drmundo": "DrMundo",
    "kogmaw": "KogMaw",
    "reksai": "RekSai",
    "khazix": "Khazix",
    "chogath": "Chogath",
    "velkoz": "Velkoz",
    "kaisa": "Kaisa",
    "belveth": "Belveth",
    "ksante": "KSante",
    "leblanc": "Leblanc",
    "fiddlesticks": "Fiddlesticks",
    "jarvaniv": "JarvanIV",
    "leesin": "LeeSin",
    "masteryi": "MasterYi",
    "missfortune": "MissFortune",
    "tahmkench": "TahmKench",
    "twistedfate": "TwistedFate",
    "xinzhao": "XinZhao",
    "aurelionsol": "AurelionSol",
}


def normalize_item_name(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name.lower())
    letters = "".join(c for c in folded if not unicodedata.combining(c)).replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", letters).strip()


def normalize_champ_slug(name: str) -> str:
    """Normaliza nome de campeão removendo acentos, espaços e pontuação (suporta PT-BR e EN)."""
    raw = (name or "").strip()
    if raw.lower().startswith("game_character_displayname_"):
        raw = raw[len("game_character_displayname_") :]
    decomposed = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", ascii_only.lower())


@dataclass(frozen=True)
class DDragonChampionMeta:
    key: str  # Chave canônica (ex: "Bard", "MonkeyKing", "Ahri")
    champion_id: int
    name: str  # Nome localizado (ex: "Bardo", "Ahri")
    tags: tuple[str, ...]
    attack_range: float
    attack_score: int
    magic_score: int
    partype: str


@dataclass(frozen=True)
class DDragonItemMeta:
    item_id: int
    name: str
    total_gold: int
    base_gold: int
    purchasable: bool
    into: tuple[int, ...]
    from_ids: tuple[int, ...]
    tags: tuple[str, ...]
    on_sr: bool = True


class DataDragonClient:
    """Baixa metadados (campeões, itens) e ícones oficiais da Riot com cache persistente em disco."""

    def __init__(self, cache_dir: Path, timeout_s: float = 4.0) -> None:
        self.cache_dir = cache_dir
        self.icons_dir = cache_dir / "icons"
        self.timeout_s = timeout_s
        self._version: str | None = None
        self._id_to_name: dict[int, str] = {}
        self._slug_to_key: dict[str, str] = dict(SPECIAL_NAME_TO_KEY)
        self._champions_by_slug: dict[str, DDragonChampionMeta] = {}
        self._items_by_id: dict[int, DDragonItemMeta] = {}
        self._item_names_pt: dict[int, str] = {}
        self._language_file = cache_dir / "client_language.txt"
        self.client_in_english = self._saved_language() == "en"

    def _saved_language(self) -> str:
        try:
            return self._language_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def learn_client_language(self, items: list[tuple[str, str]]) -> None:
        """Compara (nome no jogo, nome em português) e passa a usar os nomes que o jogador vê na loja.

        Acessa a rede na primeira vez: chamar fora do loop principal.
        """
        known = [(shown, pt) for shown, pt in items if shown and pt]
        if not known:
            return
        # Alguns nomes são iguais nas duas línguas: vale o que a maioria diz.
        english = 2 * sum(shown.lower() == pt.lower() for shown, pt in known) < len(known)
        if english != self.client_in_english:
            self.client_in_english = english
            try:
                self._language_file.write_text("en" if english else "pt", encoding="utf-8")
            except OSError:
                pass
            self._rename_items()

    def _rename_items(self) -> None:
        names = self._english_item_names() if self.client_in_english else self._item_names_pt
        self._items_by_id = {
            iid: replace(meta, name=names.get(iid) or meta.name) for iid, meta in self._items_by_id.items()
        }

    def _english_item_names(self) -> dict[int, str]:
        version = self.get_latest_version()
        path = self.cache_dir / f"item_names_en_{version}.json"
        try:
            return {int(k): str(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, AttributeError):
            pass
        raw = self._fetch_bytes(ITEMS_EN_URL_TMPL.format(version=version)) if version else None
        try:
            data = (json.loads(raw.decode("utf-8")) if raw else {}).get("data") or {}
            names = {int(k): str(v.get("name", "") or "") for k, v in data.items()}
            if names:
                path.write_text(json.dumps(names), encoding="utf-8")
            return names
        except (OSError, ValueError, AttributeError):
            return {}

    def _fetch_bytes(self, url: str) -> bytes | None:
        req = urllib.request.Request(url, headers={"User-Agent": "lol-jarvis-coach/0.3"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                if resp.status == 200:
                    return resp.read()
        except (urllib.error.URLError, TimeoutError, OSError):
            return None
        return None

    def get_latest_version(self) -> str | None:
        if self._version:
            return self._version
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        meta_file = self.cache_dir / "version.txt"

        raw = self._fetch_bytes(VERSIONS_URL)
        if raw:
            try:
                versions = json.loads(raw.decode("utf-8"))
                if isinstance(versions, list) and versions:
                    self._version = str(versions[0])
                    meta_file.write_text(self._version, encoding="utf-8")
                    return self._version
            except (json.JSONDecodeError, OSError):
                pass

        if meta_file.exists():
            cached = meta_file.read_text(encoding="utf-8").strip()
            if cached:
                self._version = cached
                return cached
        return None

    def _index_champions_payload(self, data: dict[str, Any]) -> None:
        champs = data.get("data") or {}
        for dd_key, info in champs.items():
            try:
                cid = int(info.get("key", 0))
            except (ValueError, TypeError):
                cid = 0
            name = str(info.get("name", dd_key))
            tags = tuple(str(t) for t in (info.get("tags") or []))
            stats = info.get("stats") or {}
            info_scores = info.get("info") or {}
            meta = DDragonChampionMeta(
                key=str(dd_key),
                champion_id=cid,
                name=name,
                tags=tags,
                attack_range=float(stats.get("attackrange", 175.0) or 175.0),
                attack_score=int(info_scores.get("attack", 5) or 5),
                magic_score=int(info_scores.get("magic", 5) or 5),
                partype=str(info.get("partype", "") or ""),
            )
            if cid > 0:
                self._id_to_name[cid] = name
            slug_name = normalize_champ_slug(name)
            slug_key = normalize_champ_slug(dd_key)
            self._slug_to_key[slug_name] = str(dd_key)
            self._slug_to_key[slug_key] = str(dd_key)
            self._champions_by_slug[slug_name] = meta
            self._champions_by_slug[slug_key] = meta

    def load_champion_catalog(self) -> dict[int, str]:
        """Carrega mapa {champion_id: name} e metadados de todos os campeões (PT-BR + fallback)."""
        if self._id_to_name:
            return self._id_to_name

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        version = self.get_latest_version()
        catalog_path = self.cache_dir / (f"champions_{version}.json" if version else "champions.json")
        legacy_path = self.cache_dir / "champions.json"
        data: dict[str, Any] | None = None

        if catalog_path.exists():
            try:
                data = json.loads(catalog_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = None

        if data is None and version:
            raw = self._fetch_bytes(CHAMPIONS_URL_TMPL.format(version=version)) or self._fetch_bytes(
                CHAMPIONS_EN_URL_TMPL.format(version=version)
            )
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                    catalog_path.write_bytes(raw)
                    legacy_path.write_bytes(raw)
                except (json.JSONDecodeError, OSError):
                    data = None

        if data is None and legacy_path.exists():
            try:
                data = json.loads(legacy_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = None

        if isinstance(data, dict):
            self._index_champions_payload(data)

        return self._id_to_name

    def _index_items_payload(self, data: dict[str, Any]) -> None:
        items_raw = data.get("data") or {}
        for raw_id, info in items_raw.items():
            try:
                iid = int(raw_id)
            except (TypeError, ValueError):
                continue
            gold = info.get("gold") or {}
            maps = info.get("maps") or {}
            on_sr = bool(maps.get("11", True)) if isinstance(maps, dict) else True
            into_ids: list[int] = []
            for x in info.get("into") or []:
                try:
                    into_ids.append(int(x))
                except (TypeError, ValueError):
                    pass
            from_ids: list[int] = []
            for x in info.get("from") or []:
                try:
                    from_ids.append(int(x))
                except (TypeError, ValueError):
                    pass
            self._items_by_id[iid] = DDragonItemMeta(
                item_id=iid,
                name=str(info.get("name", "") or ""),
                total_gold=int(gold.get("total", 0) or 0),
                base_gold=int(gold.get("base", 0) or 0),
                purchasable=bool(gold.get("purchasable", True)),
                into=tuple(into_ids),
                from_ids=tuple(from_ids),
                tags=tuple(str(t) for t in (info.get("tags") or [])),
                on_sr=on_sr,
            )

    def load_item_catalog(self) -> dict[int, DDragonItemMeta]:
        """Carrega o catálogo oficial de itens do patch atual (PT-BR, com cache por versão)."""
        if self._items_by_id:
            return self._items_by_id

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        version = self.get_latest_version()
        item_path = self.cache_dir / (f"items_{version}.json" if version else "items.json")
        legacy_path = self.cache_dir / "items.json"
        data: dict[str, Any] | None = None

        if item_path.exists():
            try:
                data = json.loads(item_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = None

        if data is None and version:
            raw = self._fetch_bytes(ITEMS_URL_TMPL.format(version=version))
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                    item_path.write_bytes(raw)
                    legacy_path.write_bytes(raw)
                except (json.JSONDecodeError, OSError):
                    data = None

        if data is None and legacy_path.exists():
            try:
                data = json.loads(legacy_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = None

        if isinstance(data, dict):
            self._index_items_payload(data)
            self._item_names_pt = {iid: meta.name for iid, meta in self._items_by_id.items()}
            if self.client_in_english:
                self._rename_items()

        return self._items_by_id

    def preload_all(self) -> None:
        """Pré-carrega campeões e itens em background uma única vez por patch."""
        self.load_champion_catalog()
        self.load_item_catalog()

    def get_champion_meta(self, champion_name: str, raw_champion_name: str = "") -> DDragonChampionMeta | None:
        """Retorna metadados oficiais (alcance, tags, AD/AP) se já estiverem carregados."""
        for candidate in (raw_champion_name, champion_name):
            slug = normalize_champ_slug(candidate)
            if not slug:
                continue
            if slug in self._champions_by_slug:
                return self._champions_by_slug[slug]
            key = self._slug_to_key.get(slug)
            if key and normalize_champ_slug(key) in self._champions_by_slug:
                return self._champions_by_slug[normalize_champ_slug(key)]
        return None

    def get_item_meta(self, item_id: int) -> DDragonItemMeta | None:
        return self._items_by_id.get(item_id)

    def _shop_names(self) -> dict[str, int]:
        """Nome (do cliente e em português) -> id, só do que está à venda no Summoner's Rift."""
        names: dict[str, int] = {}
        for iid, meta in list(self._items_by_id.items()):
            if meta.on_sr and meta.purchasable:
                for name in (meta.name, self._item_names_pt.get(iid, "")):
                    if name:
                        names.setdefault(normalize_item_name(name), iid)
        return names

    def find_item(self, name: str) -> int:
        """Id do item com esse nome exato, em português ou na língua do cliente (0 se não existe no patch)."""
        return self._shop_names().get(normalize_item_name(name), 0)

    def find_item_in(self, text: str) -> int:
        """Id do item citado numa frase (o nome mais longo que aparecer)."""
        words = f" {normalize_item_name(text)} "
        found = [name for name in self._shop_names() if len(name) >= 6 and f" {name} " in words]
        return self._shop_names()[max(found, key=len)] if found else 0

    def item_cost(self, item_id: int) -> tuple[int, bool, str] | None:
        """(custo total, é bota?, nome em português) se o catálogo já estiver em memória; nunca acessa a rede."""
        meta = self._items_by_id.get(item_id)
        return None if meta is None else (meta.total_gold, "Boots" in meta.tags, self._item_names_pt.get(item_id, meta.name))

    def champion_name_by_id(self, champ_id: int) -> str:
        if champ_id <= 0:
            return ""
        if not self._id_to_name:
            self.load_champion_catalog()
        return self._id_to_name.get(champ_id, f"Campeão#{champ_id}")

    def resolve_champion_key(self, champion_name: str, raw_champion_name: str = "") -> str:
        """Resolve qualquer nome PT-BR/EN ou rawChampionName para a chave de ícone Data Dragon."""
        for candidate in (raw_champion_name, champion_name):
            slug = normalize_champ_slug(candidate)
            if not slug:
                continue
            if slug in self._slug_to_key:
                return self._slug_to_key[slug]
        if not self._id_to_name:
            self.load_champion_catalog()
        for candidate in (raw_champion_name, champion_name):
            slug = normalize_champ_slug(candidate)
            if slug in self._slug_to_key:
                return self._slug_to_key[slug]
        # Fallback: usa o sufixo de rawChampionName ou limpa espaços preservando CamelCase
        fallback = raw_champion_name or champion_name or ""
        if fallback.lower().startswith("game_character_displayname_"):
            fallback = fallback[len("game_character_displayname_") :]
        return re.sub(r"[^A-Za-z0-9]", "", fallback)

    def get_map_image(self) -> Image.Image | None:
        """Imagem oficial de Summoner's Rift, usada para achar o tamanho do minimapa na tela."""
        path = self.icons_dir / "map11.png"
        if not path.exists():
            version = self.get_latest_version()
            raw = self._fetch_bytes(MAP_URL_TMPL.format(version=version)) if version else None
            if not raw:
                return None
            self.icons_dir.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        try:
            with Image.open(path) as img:
                return img.convert("RGBA")
        except OSError:
            path.unlink(missing_ok=True)
            return None

    def get_champion_icon(self, champion_name: str, raw_champion_name: str = "") -> Image.Image | None:
        """Retorna o retrato RGB do campeão do cache local ou baixa uma única vez do Data Dragon."""
        key = self.resolve_champion_key(champion_name, raw_champion_name=raw_champion_name)
        if not key:
            return None
        self.icons_dir.mkdir(parents=True, exist_ok=True)
        icon_path = self.icons_dir / f"{key}.png"

        if not icon_path.exists():
            version = self.get_latest_version()
            if not version:
                return None
            raw = self._fetch_bytes(ICON_URL_TMPL.format(version=version, key=key))
            if not raw:
                return None
            try:
                icon_path.write_bytes(raw)
            except OSError:
                return None

        try:
            with Image.open(icon_path) as im:
                return im.convert("RGB")
        except Exception:
            icon_path.unlink(missing_ok=True)
            return None
