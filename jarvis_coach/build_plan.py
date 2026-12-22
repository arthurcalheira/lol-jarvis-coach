"""Qual item o jogador está fazendo agora, quanto falta e o que comprar com o ouro atual.

Sem isto cada parte do Jarvis sugeria um item diferente (Zelo, Botas, Youmuu e Mata-Cráquens em poucos
minutos). Aqui existe UM alvo por vez: quem escolhe é o jogador, se disser, ou o estrategista; a conta de
ouro sai da receita oficial.
"""

from __future__ import annotations

import re
import threading

from .ddragon import DataDragonClient, normalize_champ_slug
from .facts import boots_are_hidden, plain_text
from .live_api import COMPLETED_ITEM_MIN_GOLD, GameSnapshot
from .mid_knowledge import suggest_next_buy

# Primeiro item fixo da pool: já vale antes de a primeira análise chegar.
FIRST_ITEM = {"irelia": 3153}
# Como o jogador chama o item quando fala, e que não é nem o nome em português nem o em inglês.
SPOKEN_NAMES = {"lamina do infinito": 3031, "bork": 3153, "botrk": 3153, "rei destruido": 3153, "kraken": 6672, "zhonya": 3157}
_PLAYER_CHOICE = re.compile(
    r"\b(proximo item (e|vai ser|sera)|vou (fazer|fechar|rushar|comprar|de)|quero (fazer|fechar|rushar|comprar))\b"
)
KEEP_TARGET_SHARE = 0.35  # com um terço do item na bolsa, trocar de alvo é jogar ouro fora


class BuildPlan:
    """Alvo de compra da partida. Escrito pela thread do estrategista e lido pelo loop principal."""

    def __init__(self) -> None:
        self.ddragon: DataDragonClient | None = None
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.target_id = 0
            self.reason = ""
            self._chosen_by_player = False

    # --- Escolha do alvo -------------------------------------------------------------
    def propose(self, name: str, reason: str, snap: GameSnapshot) -> bool:
        """Sugestão do estrategista. Não derruba a escolha do jogador nem um item já começado."""
        item_id = self.ddragon.find_item(name) if self.ddragon is not None and name else 0
        if not self._valid(item_id, snap):
            return False
        with self._lock:
            if self.target_id == item_id:
                self.reason = self.reason or reason
                return True
            if self.target_id and (self._chosen_by_player or self._progress(self.target_id, snap) >= KEEP_TARGET_SHARE):
                return False
            self.target_id, self.reason = item_id, reason
        return True

    def hear_player(self, text: str, snap: GameSnapshot) -> str:
        """"Próximo item é Infinity Edge": o que o jogador decide vale mais. Devolve o nome do item, se mudou."""
        plain = plain_text(text)
        choice = _PLAYER_CHOICE.search(plain)
        if choice is None or self.ddragon is None:
            return ""
        wish = plain[choice.end():]
        item_id = next((i for spoken, i in SPOKEN_NAMES.items() if spoken in wish), 0) or self.ddragon.find_item_in(wish)
        if not self._valid(item_id, snap):
            return ""
        with self._lock:
            self.target_id, self.reason, self._chosen_by_player = item_id, "", True
        return self._name(item_id)

    def observe(self, snap: GameSnapshot) -> None:
        """Alvo comprado sai da lista; sem alvo, vale o primeiro item padrão do campeão."""
        with self._lock:
            if self.target_id and not self._valid(self.target_id, snap):
                self.target_id, self.reason, self._chosen_by_player = 0, "", False
            if not self.target_id and not snap.me.completed_items:
                first = FIRST_ITEM.get(normalize_champ_slug(snap.me.raw_champion_name or snap.me.champion), 0)
                if self._valid(first, snap):
                    self.target_id = first

    def _valid(self, item_id: int, snap: GameSnapshot) -> bool:
        meta = self.ddragon.get_item_meta(item_id) if self.ddragon is not None and item_id else None
        if meta is None or not meta.on_sr or not meta.purchasable or any(it.item_id == item_id for it in snap.me.items):
            return False
        if "Boots" in meta.tags:
            has_finished_boots = any(it.is_boots and it.price > 300 for it in snap.me.items)
            return meta.total_gold > 300 and not has_finished_boots and not boots_are_hidden(snap)
        return meta.total_gold >= COMPLETED_ITEM_MIN_GOLD

    # --- Conta do ouro ---------------------------------------------------------------
    def _name(self, item_id: int) -> str:
        meta = self.ddragon.get_item_meta(item_id) if self.ddragon is not None else None
        return meta.name if meta is not None else ""

    def _missing(self, item_id: int, bag: list[int]) -> int:
        """Ouro que falta para o item, descontando da bolsa cada componente usado."""
        if item_id in bag:
            bag.remove(item_id)
            return 0
        meta = self.ddragon.get_item_meta(item_id) if self.ddragon is not None else None
        if meta is None:
            return 0
        parts = [p for p in meta.from_ids if self.ddragon is not None and self.ddragon.get_item_meta(p) is not None]
        combine = meta.total_gold - sum(self.ddragon.get_item_meta(p).total_gold for p in parts)  # type: ignore[union-attr]
        return combine + sum(self._missing(p, bag) for p in parts)

    @staticmethod
    def _bag(snap: GameSnapshot) -> list[int]:
        return [it.item_id for it in snap.me.items if it.slot != 6 for _ in range(max(1, it.count))]

    def _progress(self, item_id: int, snap: GameSnapshot) -> float:
        meta = self.ddragon.get_item_meta(item_id) if self.ddragon is not None else None
        return 1.0 - self._missing(item_id, self._bag(snap)) / meta.total_gold if meta is not None and meta.total_gold else 0.0

    @property
    def target(self) -> str:
        return self._name(self.target_id) if self.target_id else ""

    def missing_gold(self, snap: GameSnapshot) -> int:
        """Quanto falta juntar para fechar o alvo com o que já está na bolsa (0 = já dá)."""
        return max(0, self._missing(self.target_id, self._bag(snap)) - int(snap.my_gold)) if self.target_id else 0

    def buys_now(self, snap: GameSnapshot) -> str:
        """O que o ouro atual compra em direção ao alvo: ele mesmo, ou o componente mais caro que cabe."""
        if not self.target_id:
            hint = re.search(r"já fecha:? ([^,(+/]+)", suggest_next_buy(snap, ddragon=self.ddragon), flags=re.IGNORECASE)
            return hint.group(1).strip() if hint else ""
        if self.missing_gold(snap) == 0:
            return self.target
        bag, gold, picked = self._bag(snap), int(snap.my_gold), []
        while len(picked) < 2:
            cost, item_id = self._best_part(self.target_id, list(bag), gold)
            if not item_id:
                break
            picked.append(self._name(item_id))
            gold -= cost
            self._missing(item_id, bag)  # gasta da bolsa o que ele aproveita
            bag.append(item_id)
        return " e ".join(picked)

    def _best_part(self, target_id: int, bag: list[int], gold: int) -> tuple[int, int]:
        """(custo que falta, id) do componente mais caro da receita que ainda não está na bolsa e cabe no ouro."""
        best = (0, 0, 0)  # (preço cheio, custo que falta, id)
        queue = [target_id]
        while queue:
            item_id = queue.pop()
            if item_id in bag:
                bag.remove(item_id)
                continue
            meta = self.ddragon.get_item_meta(item_id) if self.ddragon is not None else None
            if meta is None:
                continue
            cost = self._missing(item_id, list(bag))
            if item_id != target_id and cost <= gold and meta.total_gold > best[0]:
                best = (meta.total_gold, cost, item_id)
            queue.extend(meta.from_ids)
        return best[1], best[2]

    def context(self, snap: GameSnapshot) -> str:
        """Linha que entra em todos os prompts, para voz e estrategista falarem do mesmo item."""
        if not self.target_id:
            return ""
        missing = self.missing_gold(snap)
        state = "JÁ TEM ouro para fechar" if missing == 0 else f"faltam {missing} de ouro"
        now = self.buys_now(snap)
        step = f"; com o ouro de agora compra {now}" if now and missing else ""
        who = " (escolhido pelo jogador)" if self._chosen_by_player else ""
        return (
            f"ITEM ALVO: {self.target}{who}, {state}{step}. Se ele perguntar que item fazer, responda este, com este nome. "
            "Vale mais que qualquer outra sugestão de compra."
        )
