"""Motor de inteligência tática de Mid Lane (nível Challenger / estilo Faker, Season 2026).

Combina os dados oficiais do patch atual (Riot Live Client Data API + Riot Data Dragon
`champion.json`/`item.json`) com conhecimento pro curado de Mid Lane (<0,2 ms, zero IA local):
- Relógio exato de waves e Waves de Canhão (Season 2026: encontro inicial Mid ~01:05,
  a cada 30s até 14:00 com canhão a cada 3 waves; a cada 25s após 14:00 com canhão a cada 2 waves).
- Classificação automática de TODOS os ~170+ campeões (usando `attackrange`, `tags` e `info` do
  Data Dragon + refinamentos curados de cura pesada, CC pesado e junglers de gank cedo).
- Calculadora dinâmica de próximo item/recall: lê os componentes no seu inventário e cruza com
  as receitas `into` do `item.json` da Riot para dizer exatamente o que você fecha agora ou quanto
  ouro falta para fechar seu próximo spike.
- Matchup Mid (Range vs Melee, TP vs Ignite, diff real de CS/nível/itens, runa keystone),
  contra-itemização (RM/Armadura/anti-cura inimiga) e regra de troca Mid -> Side lane.
"""

from __future__ import annotations

from dataclasses import dataclass

from .ddragon import DataDragonClient, normalize_champ_slug
from .live_api import GameSnapshot, PlayerInfo


@dataclass(frozen=True)
class ChampProfile:
    archetype: str
    damage: str  # "AP", "AD", "MIXED"
    ranged: bool = True
    heavy_heal: bool = False
    heavy_cc: bool = False
    early_ganker: bool = False


# Refinamentos curados de meta (cura pesada, CC pesado, junglers de gank cedo, arquétipos Mid).
# Para qualquer campeão fora desta lista (incluindo lançamentos), inferimos automaticamente pelo Data Dragon!
CHAMP_PROFILES: dict[str, ChampProfile] = {
    # Mid laners clássicos & meta
    "ahri": ChampProfile("burst_mage", "AP", True, False, True),
    "orianna": ChampProfile("control_mage", "AP", True, False, True),
    "syndra": ChampProfile("control_mage", "AP", True, False, True),
    "viktor": ChampProfile("control_mage", "AP", True, False, False),
    "azir": ChampProfile("control_mage", "AP", True, False, True),
    "taliyah": ChampProfile("roamer", "AP", True, False, True),
    "hwei": ChampProfile("control_mage", "AP", True, False, True),
    "aurora": ChampProfile("burst_mage", "AP", True, False, False),
    "mel": ChampProfile("control_mage", "AP", True, False, True),
    "lux": ChampProfile("artillery_mage", "AP", True, False, True),
    "xerath": ChampProfile("artillery_mage", "AP", True, False, False),
    "velkoz": ChampProfile("artillery_mage", "AP", True, False, False),
    "ziggs": ChampProfile("artillery_mage", "AP", True, False, False),
    "veigar": ChampProfile("burst_mage", "AP", True, False, True),
    "annie": ChampProfile("burst_mage", "AP", True, False, True),
    "lissandra": ChampProfile("control_mage", "AP", True, False, True),
    "malzahar": ChampProfile("control_mage", "AP", True, False, True),
    "anivia": ChampProfile("control_mage", "AP", True, False, True),
    "twistedfate": ChampProfile("roamer", "AP", True, False, True),
    "galio": ChampProfile("roamer", "AP", False, False, True),
    "ryze": ChampProfile("battlemage", "AP", True, False, True),
    "cassiopeia": ChampProfile("battlemage", "AP", True, True, True),
    "vladimir": ChampProfile("battlemage", "AP", True, True, False),
    "swain": ChampProfile("battlemage", "AP", True, True, True),
    "aurelionsol": ChampProfile("battlemage", "AP", True, False, True),
    "vex": ChampProfile("burst_mage", "AP", True, False, True),
    "neeko": ChampProfile("burst_mage", "AP", True, False, True),
    "zoe": ChampProfile("artillery_mage", "AP", True, False, True),
    "leblanc": ChampProfile("ap_assassin", "AP", True, False, True),
    "fizz": ChampProfile("ap_assassin", "AP", False, False, True),
    "katarina": ChampProfile("ap_assassin", "AP", False, False, False),
    "akali": ChampProfile("ap_assassin", "AP", False, False, False),
    "ekko": ChampProfile("ap_assassin", "AP", False, False, False),
    "kassadin": ChampProfile("ap_assassin", "AP", False, False, False),
    "sylas": ChampProfile("skirmisher", "AP", False, True, True),
    "diana": ChampProfile("ap_assassin", "AP", False, False, True),
    "zed": ChampProfile("ad_assassin", "AD", False, False, False),
    "talon": ChampProfile("ad_assassin", "AD", False, False, False),
    "qiyana": ChampProfile("ad_assassin", "AD", False, False, True),
    "naafiri": ChampProfile("ad_assassin", "AD", False, False, False),
    "yasuo": ChampProfile("skirmisher", "AD", False, False, True),
    "yone": ChampProfile("skirmisher", "MIXED", False, False, True),
    "irelia": ChampProfile("skirmisher", "AD", False, True, True),
    "akshan": ChampProfile("marksman", "AD", True, False, False),
    "tristana": ChampProfile("marksman", "AD", True, False, False),
    "corki": ChampProfile("marksman", "MIXED", True, False, False),
    "smolder": ChampProfile("marksman", "MIXED", True, False, False),
    "jayce": ChampProfile("artillery_mage", "AD", True, False, False),
    "pantheon": ChampProfile("bruiser", "AD", False, False, True, True),
    # Junglers & ameaças de gank
    "leesin": ChampProfile("bruiser", "AD", False, False, False, True),
    "elise": ChampProfile("ap_assassin", "AP", True, False, True, True),
    "jarvaniv": ChampProfile("bruiser", "AD", False, False, True, True),
    "xinzhao": ChampProfile("bruiser", "AD", False, True, True, True),
    "vi": ChampProfile("bruiser", "AD", False, False, True, True),
    "reksai": ChampProfile("bruiser", "AD", False, True, True, True),
    "shaco": ChampProfile("ad_assassin", "AD", False, False, False, True),
    "nunu": ChampProfile("tank", "AP", False, True, True, True),
    "zac": ChampProfile("tank", "AP", False, True, True, True),
    "sejuani": ChampProfile("tank", "AP", False, False, True, True),
    "amumu": ChampProfile("tank", "AP", False, False, True, True),
    "maokai": ChampProfile("tank", "AP", False, True, True, True),
    "viego": ChampProfile("skirmisher", "AD", False, True, False, False),
    "khazix": ChampProfile("ad_assassin", "AD", False, False, False, False),
    "kayn": ChampProfile("bruiser", "AD", False, True, False, False),
    "briar": ChampProfile("bruiser", "AD", False, True, True, True),
    "warwick": ChampProfile("bruiser", "MIXED", False, True, True, True),
    "hecarim": ChampProfile("bruiser", "AD", False, True, True, True),
    "nocturne": ChampProfile("ad_assassin", "AD", False, False, True, False),
    "evelynn": ChampProfile("ap_assassin", "AP", False, False, True, False),
    "graves": ChampProfile("marksman", "AD", True, False, False, False),
    "kindred": ChampProfile("marksman", "AD", True, True, False, True),
    "lillia": ChampProfile("battlemage", "AP", True, True, True, False),
    "nidalee": ChampProfile("ap_assassin", "AP", True, True, False, True),
    "masteryi": ChampProfile("skirmisher", "AD", False, False, False, False),
    "volibear": ChampProfile("bruiser", "MIXED", False, True, True, True),
    "monkeyking": ChampProfile("bruiser", "AD", False, False, True, False),
    "wukong": ChampProfile("bruiser", "AD", False, False, True, False),
    "skarner": ChampProfile("tank", "AD", False, False, True, True),
    # Top / Bot / Sup com cura ou CC relevante para itemização do Mid
    "aatrox": ChampProfile("bruiser", "AD", False, True, True),
    "drmundo": ChampProfile("tank", "MIXED", False, True, False),
    "darius": ChampProfile("bruiser", "AD", False, True, False),
    "fiora": ChampProfile("skirmisher", "AD", False, True, False),
    "illaoi": ChampProfile("bruiser", "AD", False, True, False),
    "mordekaiser": ChampProfile("bruiser", "AP", False, True, False),
    "renekton": ChampProfile("bruiser", "AD", False, True, True),
    "soraka": ChampProfile("enchanter", "AP", True, True, False),
    "yuumi": ChampProfile("enchanter", "AP", True, True, False),
    "nami": ChampProfile("enchanter", "AP", True, True, True),
    "sona": ChampProfile("enchanter", "AP", True, True, True),
    "milio": ChampProfile("enchanter", "AP", True, True, False),
    "lulu": ChampProfile("enchanter", "AP", True, False, True),
    "bard": ChampProfile("roamer", "AP", True, True, True),
    "bardo": ChampProfile("roamer", "AP", True, True, True),
    "leona": ChampProfile("engage_sup", "AP", False, False, True),
    "nautilus": ChampProfile("engage_sup", "AP", False, False, True),
    "thresh": ChampProfile("engage_sup", "AP", True, False, True),
    "blitzcrank": ChampProfile("engage_sup", "AP", False, False, True),
    "alistar": ChampProfile("engage_sup", "AP", False, True, True),
    "rell": ChampProfile("engage_sup", "AP", False, False, True),
    "pyke": ChampProfile("ad_assassin", "AD", False, True, True),
    "jinx": ChampProfile("marksman", "AD", True, False, False),
    "kaisa": ChampProfile("marksman", "MIXED", True, False, False),
    "caitlyn": ChampProfile("marksman", "AD", True, False, False),
    "ezreal": ChampProfile("marksman", "MIXED", True, False, False),
    "jhin": ChampProfile("marksman", "AD", True, False, True),
    "draven": ChampProfile("marksman", "AD", True, False, False),
    "samira": ChampProfile("marksman", "AD", True, True, False),
    "aphelios": ChampProfile("marksman", "AD", True, True, False),
    "vayne": ChampProfile("marksman", "AD", True, False, False),
    "ashe": ChampProfile("marksman", "AD", True, False, True),
    "varus": ChampProfile("marksman", "MIXED", True, False, True),
}

DEFAULT_PROFILE = ChampProfile("burst_mage", "MIXED", True, False, False)

# Breakpoints clássicos de fallback caso o item.json do Data Dragon ainda não esteja em cache
RECALL_BREAKPOINTS: dict[str, tuple[tuple[int, str], ...]] = {
    "AP": ((1200, "Capítulo Perdido / Bastão Desnecessariamente Grande"), (900, "Códex Demoníaco / Botas + Componente")),
    "AD": ((1100, "Botas / Picareta + Espada Longa"), (1000, "Punhal Serrilhado / Componente")),
    "MIXED": ((1200, "Componente principal + Botas"), (900, "Componente inicial + Ward de Controle")),
}

# Breakpoints específicos da pool principal do jogador (Mono Irelia + reservas Akali / Ahri)
CHAMPION_RECALL_BREAKPOINTS: dict[str, tuple[tuple[int, str], ...]] = {
    "irelia": (
        (1200, "Cetro Vampírico + Botas (enorme sustain na lane)"),
        (900, "Cetro Vampírico (1º recall clássico da Irelia — já fecha sustain!)"),
    ),
    "akali": (
        (1100, "Alternador Hextec (pico forte de burst)"),
        (850, "Varinha Explosiva / Botas + Componente"),
    ),
    "ahri": (
        (1200, "Capítulo Perdido (mana infinita e waveclear)"),
        (900, "Códex Demoníaco / Botas + Tomo Amplificador"),
    ),
}

# Notas táticas estilo Challenger/Faker específicas para a pool do jogador
CHAMPION_POOL_PLAYBOOK: dict[str, dict[str, str]] = {
    "irelia": {
        "early": (
            "IRELIA MID: empilhe 4 stacks da passiva com Q nos 3 melee da 1ª/2ª wave; corrida do nível 2 é kill window; "
            "puxar wave para perto da sua torre (freeze/pull) dá pista longa pra perseguir com resets de Q; 1º spike crítico: Cetro Vampírico (900g) e BORK (Q dá 1-shot nos magos)."
        ),
        "mid_late": (
            "IRELIA MID/LATE: com Espada do Rei Destruído você domina 1v1 na side lane — puxe a side e use minions magos "
            "como ponte de Q; evite entrar primeiro em teamfight contra muito CC sem flash ou flanco."
        ),
    },
    "akali": {
        "early": (
            "AKALI MID: preserve vida nos níveis 1-2 (não perca HP de graça por 1 minion); espere nível 3 para trocas "
            "curtas e nível 6 para all-in; NUNCA gaste W (fumaça) de bobeira sem visão do jungler inimigo."
        ),
        "mid_late": (
            "AKALI MID/LATE: jogue na side lane buscando flancos nos carregadores inimigos; guarde R2 para finalizar ou sair."
        ),
    },
    "ahri": {
        "early": (
            "AHRI MID: controle a wave com Q para ter prioridade pro seu jungler; guarde o E (Encanto) para cancelar dashes "
            "inimigos em vez de jogar no escuro; nível 6 + Capítulo Perdido abre janelas de roam/skirmish no rio."
        ),
        "mid_late": (
            "AHRI MID/LATE: use R para criar pickoffs com visão no rio/selva antes dos objetivos e controle a wave do Mid antes de rotacionar."
        ),
    },
}


def analyze_draft_for_pool(
    my_champion: str,
    enemy_champions: tuple[str, ...],
    bans: tuple[str, ...],
    main_champion: str = "Irelia",
    backup_champions: tuple[str, ...] = ("Akali", "Ahri"),
    ddragon: DataDragonClient | None = None,
) -> str:
    """Analisa o Champ Select especificamente para a pool do jogador (Mono Irelia -> Akali / Ahri)."""
    main_slug = normalize_champ_slug(main_champion)
    banned_slugs = {normalize_champ_slug(b) for b in bans if b}
    enemy_slugs = {normalize_champ_slug(e) for e in enemy_champions if e}
    my_slug = normalize_champ_slug(my_champion)

    enemy_profs = [get_champ_profile(e, ddragon=ddragon) for e in enemy_champions if e]
    heavy_cc_count = sum(1 for p in enemy_profs if p.heavy_cc)
    squishy_count = sum(
        1 for p in enemy_profs if p.archetype in {"control_mage", "burst_mage", "artillery_mage", "marksman", "enchanter"}
    )

    main_unavailable = main_slug in banned_slugs or main_slug in enemy_slugs
    if my_slug:
        if my_slug == main_slug:
            extra = (
                "Inimigo tem muito CC -> priorize Tenacidade/Passos de Mercúrio e espere CC chave antes de dar all-in."
                if heavy_cc_count >= 2
                else "Comp inimiga favorável para Irelia -> jogue agressivo com 4 stacks e busque BORK rápido."
            )
            return f"POOL (Mono {main_champion} confirmado): {extra}"
        return f"POOL (Reserva {my_champion} escolhido; main={main_champion}): adapte runas/feitiço ao matchup."

    if not main_unavailable:
        return (
            f"POOL DO JOGADOR: Mono {main_champion} está LIVRE! Recomende {main_champion} "
            f"(se inimigo tiver muito CC pesado, lembre de Tenacidade/Ventos Revigorantes)."
        )

    # Irelia banida ou pega pelo inimigo -> decide entre Akali e Ahri com base na comp inimiga!
    backups = list(backup_champions) or ["Akali", "Ahri"]
    reason_status = f"{main_champion} foi BANIDA" if main_slug in banned_slugs else f"Inimigo pegou {main_champion}"
    if heavy_cc_count >= 2 and any(normalize_champ_slug(b) == "ahri" for b in backups):
        rec = "Ahri (mais segura contra o CC pesado inimigo, garante waveclear e pickoff com Encanto)"
    elif squishy_count >= 3 and any(normalize_champ_slug(b) == "akali" for b in backups):
        rec = "Akali (comp inimiga frágil — alto potencial de assassinato no nível 6 e pressão na side)"
    else:
        rec = f"{backups[0]} ou {backups[1]}" if len(backups) >= 2 else backups[0]
    return f"POOL DO JOGADOR: {reason_status}! Reservas oficiais: {', '.join(backups)}. Melhor encaixe aqui: {rec}."


def get_champ_profile(
    champion_name: str,
    raw_champion_name: str = "",
    ddragon: DataDragonClient | None = None,
) -> ChampProfile:
    """Retorna perfil tático combinando curadoria pro + metadados dinâmicos do Data Dragon."""
    for cand in (raw_champion_name, champion_name):
        slug = normalize_champ_slug(cand)
        if slug and slug in CHAMP_PROFILES:
            return CHAMP_PROFILES[slug]

    # Fallback automático via Riot Data Dragon (`champion.json` oficial do patch atual)
    if ddragon is not None:
        meta = ddragon.get_champion_meta(champion_name, raw_champion_name=raw_champion_name)
        if meta is not None:
            ranged = meta.attack_range >= 300.0
            if meta.magic_score >= meta.attack_score + 2:
                damage = "AP"
            elif meta.attack_score >= meta.magic_score + 2:
                damage = "AD"
            else:
                damage = "MIXED"

            tags = set(meta.tags)
            if "Assassin" in tags:
                arch = "ap_assassin" if damage == "AP" else "ad_assassin"
            elif "Mage" in tags:
                arch = "control_mage"
            elif "Marksman" in tags:
                arch = "marksman"
            elif "Tank" in tags:
                arch = "tank"
            elif "Support" in tags:
                arch = "enchanter" if ranged else "engage_sup"
            else:
                arch = "bruiser"
            return ChampProfile(archetype=arch, damage=damage, ranged=ranged)

    return DEFAULT_PROFILE


@dataclass(frozen=True)
class WaveClockInfo:
    wave_number: int
    seconds_to_next_mid_meet: float
    next_is_cannon: bool
    seconds_to_next_cannon: float
    summary: str


def analyze_wave_clock(game_time_s: float) -> WaveClockInfo:
    """Calcula a chegada exata das waves e waves de canhão no Mid (Season 2026).

    Na Season 2026, a 1ª wave nasce ~30s mais cedo (chegada no Mid ~01:05 = 65s).
    - Até 14:00 (840s): wave a cada 30s, canhão a cada 3 waves (waves 3, 6, 9, ...).
    - Após 14:00: wave a cada 25s, canhão a cada 2 waves.
    """
    first_meet_s = 65.0
    if game_time_s < first_meet_s:
        rem = first_meet_s - game_time_s
        return WaveClockInfo(
            wave_number=0,
            seconds_to_next_mid_meet=rem,
            next_is_cannon=False,
            seconds_to_next_cannon=rem + 60.0,
            summary=f"1ª wave encontra no Mid em {int(rem)}s",
        )

    if game_time_s < 840.0:
        interval = 30.0
        elapsed = game_time_s - first_meet_s
        wave_num = int(elapsed // interval) + 1
        next_wave = wave_num + 1
        sec_next = (wave_num * interval) - elapsed
        next_is_cannon = (next_wave % 3) == 0
        waves_until_cannon = (3 - (wave_num % 3)) % 3
        if waves_until_cannon == 0:
            waves_until_cannon = 3
        sec_cannon = sec_next + (waves_until_cannon - 1) * interval
    else:
        interval = 25.0
        elapsed_late = game_time_s - 840.0
        late_idx = int(elapsed_late // interval) + 1
        wave_num = 26 + late_idx
        next_wave = wave_num + 1
        sec_next = (late_idx * interval) - elapsed_late
        next_is_cannon = (next_wave % 2) == 0
        sec_cannon = sec_next if next_is_cannon else sec_next + interval

    if next_is_cannon:
        summary = f"Wave {wave_num} no Mid | WAVE DE CANHÃO chega em {int(sec_next)}s (janela ideal para crash + recall!)"
    else:
        summary = f"Wave {wave_num} no Mid | Próx. wave em {int(sec_next)}s | Canhão em {int(sec_cannon)}s"

    return WaveClockInfo(
        wave_number=wave_num,
        seconds_to_next_mid_meet=sec_next,
        next_is_cannon=next_is_cannon,
        seconds_to_next_cannon=sec_cannon,
        summary=summary,
    )


def has_spell(player: PlayerInfo, *hints: str) -> bool:
    joined = " ".join(player.spells).lower()
    return any(h in joined for h in hints)


_ADC_ITEM_TAGS = frozenset({"CriticalStrike", "AttackSpeed", "OnHit", "Boots"})


def suggest_next_buy(snap: GameSnapshot, ddragon: DataDragonClient | None = None) -> str:
    """Calcula pelo `item.json` da Riot o que você fecha agora ou quanto falta pro próximo spike."""
    gold = int(snap.my_gold)
    if snap.me.is_full_build:
        return f"Build completa, {gold}g livres: só elixir e ward de controle (não precisa de base por ouro)"
    if ddragon is not None:
        owned_ids = [it.item_id for it in snap.me.items if it.slot != 6 and it.item_id > 0]
        owned_counts: dict[int, int] = {}
        for iid in owned_ids:
            owned_counts[iid] = owned_counts.get(iid, 0) + 1

        # Encontra upgrades diretos a partir dos componentes que o jogador JÁ comprou
        upgrade_candidates: dict[int, tuple[int, str, int]] = {}  # target_id -> (remaining_gold, name, total_gold)
        for iid in owned_counts:
            meta = ddragon.get_item_meta(iid)
            if meta is None or not meta.into:
                continue
            for target_id in meta.into:
                target = ddragon.get_item_meta(target_id)
                if target is None or not target.purchasable or not target.on_sr or target.total_gold < 1100:
                    continue
                if target_id in owned_counts:
                    continue
                # O mesmo componente serve a builds diferentes: atirador não fecha Youmuu com a Espada Longa.
                if snap.me.position == "ADC" and not _ADC_ITEM_TAGS.intersection(target.tags):
                    continue
                # Botas melhoradas a partir de botas já prontas vêm da missão de rota, não da loja.
                if "Boots" in target.tags and "Boots" in meta.tags and meta.total_gold > 300:
                    continue
                # Calcula custo restante subtraindo componentes da receita que o jogador já possui
                temp_counts = dict(owned_counts)
                owned_value = 0
                for comp_id in target.from_ids:
                    if temp_counts.get(comp_id, 0) > 0:
                        temp_counts[comp_id] -= 1
                        comp_meta = ddragon.get_item_meta(comp_id)
                        if comp_meta is not None:
                            owned_value += comp_meta.total_gold
                remaining = target.total_gold - owned_value
                if remaining <= 0:
                    continue
                prev = upgrade_candidates.get(target_id)
                if prev is None or remaining < prev[0]:
                    upgrade_candidates[target_id] = (remaining, target.name, target.total_gold)

        if upgrade_candidates:
            # Prioriza itens grandes (>= 2200g) que já fecham agora ou estão a <= 450g
            affordable = [
                (total, rem, name)
                for rem, name, total in upgrade_candidates.values()
                if rem <= gold
            ]
            if affordable:
                affordable.sort(key=lambda x: (-x[0], x[1]))
                best_names = ", ".join(x[2] for x in affordable[:2])
                return f"Com {gold}g você JÁ FECHA: {best_names}"

            near = [
                (rem - gold, name, rem)
                for rem, name, total in upgrade_candidates.values()
                if total >= 2200 and 0 < (rem - gold) <= 450
            ]
            if near:
                near.sort(key=lambda x: x[0])
                missing, name, _ = near[0]
                return f"Faltam só {missing}g para fechar {name} (segure mais 1-2 waves se for seguro)"

    # Daqui para baixo são compras de PRIMEIRO recall: não fazem sentido com item grande já fechado.
    if snap.phase != "early_lane" or snap.me.completed_items:
        return ""

    # Fallback específico do campeão (ex: Irelia 900g Cetro Vampírico, Akali 1100g Alternador, Ahri 1200g Capítulo)
    my_slug = normalize_champ_slug(snap.me.raw_champion_name or snap.me.champion)
    if my_slug in CHAMPION_RECALL_BREAKPOINTS:
        for gold_needed, item_hint in CHAMPION_RECALL_BREAKPOINTS[my_slug]:
            if gold >= gold_needed:
                return f"{gold}g já fecha {item_hint}"

    # Fallback limpo por tipo de dano (ou stats reais da Live API)
    my_prof = get_champ_profile(snap.me.champion, snap.me.raw_champion_name, ddragon=ddragon)
    dmg = my_prof.damage
    if dmg == "MIXED":
        if snap.my_ap >= 30 and snap.my_ap > snap.my_ad:
            dmg = "AP"
        elif snap.my_ad >= 75:
            dmg = "AD"
    for gold_needed, item_hint in RECALL_BREAKPOINTS.get(dmg, RECALL_BREAKPOINTS["MIXED"]):
        if gold >= gold_needed:
            return f"{gold}g já fecha {item_hint}"
    return ""


def _detect_enemy_item_counters(
    snap: GameSnapshot, ddragon: DataDragonClient | None, my_damage: str = "MIXED"
) -> list[str]:
    """Detecta se o time inimigo já fechou muita RM, Armadura ou itens de cura."""
    mr_builders = 0
    armor_builders = 0
    for enemy in snap.enemies:
        has_mr = False
        has_armor = False
        for it in enemy.items:
            if it.slot == 6:
                continue
            meta = ddragon.get_item_meta(it.item_id) if ddragon is not None else None
            if meta is not None and meta.total_gold >= 1000:
                if "SpellBlock" in meta.tags:
                    has_mr = True
                if "Armor" in meta.tags:
                    has_armor = True
            else:
                lname = it.name.lower()
                if any(k in lname for k in ("mercúrio", "mercury", "malmortius", "hexdrinker", "banshee", "kaenic", "semblante", "visage")):
                    has_mr = True
                if any(k in lname for k in ("aço galvanizado", "steelcaps", "zhonya", "coração congelado", "randuin", "espinhos", "thornmail")):
                    has_armor = True
        if has_mr:
            mr_builders += 1
        if has_armor:
            armor_builders += 1

    notes: list[str] = []
    if mr_builders >= 2 and my_damage != "AD":
        notes.append(f"{mr_builders} inimigos com RM -> penetração mágica (Criptoflora/Cajado do Vazio) ganha muito valor")
    if armor_builders >= 2 and my_damage != "AP":
        notes.append(f"{armor_builders} inimigos com Armadura -> penetração física (Serylda/Lembranças do Lorde) ganha valor")
    return notes


def analyze_matchup_and_threats(snap: GameSnapshot, ddragon: DataDragonClient | None = None) -> str:
    """Gera bloco compacto de inteligência Challenger/Faker para injetar no prompt do Jarvis."""
    lines: list[str] = []
    in_lane = snap.phase == "early_lane"

    # 1. Relógio exato de waves / canhão (só orienta recall na fase de rotas)
    if in_lane:
        lines.append(f"WAVE CLOCK: {analyze_wave_clock(snap.game_time_s).summary}")

    # 1b. Playbook Challenger específico da pool do jogador (Irelia / Akali / Ahri)
    my_slug = normalize_champ_slug(snap.me.raw_champion_name or snap.me.champion)
    playbook = CHAMPION_POOL_PLAYBOOK.get(my_slug)
    if playbook:
        phase_key = "early" if in_lane else "mid_late"
        lines.append(f"PLAYBOOK DO CAMPEÃO: {playbook[phase_key]}")

    # 2. Matchup Mid (arquétipo + alcance real + diff real + feitiços + runa)
    my_prof = get_champ_profile(snap.me.champion, snap.me.raw_champion_name, ddragon=ddragon)
    my_ranged = (snap.my_attack_range >= 300.0) if snap.my_attack_range > 0 else my_prof.ranged

    if in_lane and snap.lane_opponent:
        opp = snap.lane_opponent
        opp_prof = get_champ_profile(opp.champion, opp.raw_champion_name, ddragon=ddragon)
        cs_diff = snap.me.cs - opp.cs
        lvl_diff = snap.me.level - opp.level
        item_diff = snap.me.item_gold_total - opp.item_gold_total

        lane_notes: list[str] = [
            f"Diff vs {opp.champion}: CS {cs_diff:+d}, Nível {lvl_diff:+d}, Itens {item_diff:+d}g"
        ]
        if my_ranged and not opp_prof.ranged:
            lane_notes.append("Range vs Melee (puna CS dele, cuide de all-in nv3/nv6)")
        elif not my_ranged and opp_prof.ranged:
            lane_notes.append("Melee vs Range (preserve vida nv1-2, jogue no bounce/all-in nv3/nv6)")

        my_tp = has_spell(snap.me, "teleport", "teleporte")
        opp_ignite = has_spell(opp, "ignite", "incendiar")
        if my_tp and opp_ignite:
            lane_notes.append("Você tem TP vs Ignite inimigo (priorize tempo/recall limpo, evite all-in coinflip)")
        elif has_spell(snap.me, "ignite", "incendiar") and has_spell(opp, "teleport", "teleporte"):
            lane_notes.append("Você tem Ignite vs TP inimigo (pressione kill/forçar TP cedo)")

        if opp.level >= 6 and snap.me.level < 6:
            lane_notes.append(f"PERIGO: {opp.champion} já pegou nível 6 e você ainda é nível {snap.me.level}!")

        lines.append("MATCHUP MID: " + " | ".join(lane_notes))

    # 3. Breakpoint / próximo item exato via Data Dragon `item.json`
    buy_hint = suggest_next_buy(snap, ddragon=ddragon)
    if buy_hint:
        lines.append(f"COMPRA / RECALL: {buy_hint}")

    # 4. Ameaça principal inimiga + perfil de dano/cura/CC + contra-itemização
    if snap.enemies:
        fed_enemy = max(
            snap.enemies,
            key=lambda e: (e.kills * 2 + e.assists - e.deaths) * 300 + e.item_gold_total + e.level * 200,
        )
        enemy_profs = [
            (e, get_champ_profile(e.champion, e.raw_champion_name, ddragon=ddragon))
            for e in snap.enemies
        ]
        ad_count = sum(1 for _, p in enemy_profs if p.damage == "AD")
        ap_count = sum(1 for _, p in enemy_profs if p.damage == "AP")
        healers = [e.champion for e, p in enemy_profs if p.heavy_heal]
        cc_champs = [e.champion for e, p in enemy_profs if p.heavy_cc]

        threats: list[str] = [f"Maior ameaça inimiga: {fed_enemy.champion} ({fed_enemy.kda_str}, nv{fed_enemy.level})"]
        if ad_count >= 4:
            threats.append("Comp inimiga pesada em AD (Armadura/Zhonya alto valor)")
        elif ap_count >= 4:
            threats.append("Comp inimiga pesada em AP (RM/Banshee/Mercúrio alto valor)")
        if len(healers) >= 2:
            threats.append(f"Muita cura inimiga ({', '.join(healers[:3])}) -> considere anti-cura")
        if len(cc_champs) >= 3:
            threats.append("CC pesado inimigo -> Tenacidade/Banshee/posicionamento")

        if in_lane and snap.enemy_jungler:
            jg_prof = get_champ_profile(
                snap.enemy_jungler.champion, snap.enemy_jungler.raw_champion_name, ddragon=ddragon
            )
            if jg_prof.early_ganker:
                threats.append(f"{snap.enemy_jungler.champion} é jungler de gank agressivo cedo")

        threats.extend(_detect_enemy_item_counters(snap, ddragon, my_prof.damage))
        lines.append("INTEL DE COMPOSIÇÃO: " + " | ".join(threats))

    # 5. Troca Mid -> Side lane (mid game). No late a prioridade é número e objetivo, não side.
    if snap.phase == "mid_game" or (in_lane and snap.turrets_down(lane="BOT")):
        tp_note = "jogue na side do MESMO lado do próximo objetivo; a oposta só com o Teleporte visivelmente pronto na tela."
        lines.append(f"MACRO MID GAME: {tp_note}")
    elif snap.phase == "late_game":
        lines.append(
            f"MACRO LATE GAME: {snap.allies_alive} aliados vivos x {snap.enemies_alive} inimigos vivos. "
            "Não morra sozinho em side; jogue em torno de Barão/Ancião com visão."
        )

    return "\n".join(lines)
