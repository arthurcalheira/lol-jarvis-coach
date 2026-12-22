"""Textos e contexto compartilhados pelos dois cérebros (Gemini Live e REST).

As regras de jogo ficam em um lugar só: se cada cérebro tiver a própria cópia, uma delas envelhece
e o Jarvis passa a dar calls diferentes conforme o modo de voz.
"""

from __future__ import annotations

from .ddragon import DataDragonClient
from .facts import Sightings, situation
from . import macro_guide
from .live_api import GameSnapshot
from .mid_knowledge import analyze_matchup_and_threats

GAME_PLAN_RULES = """\
FATOS ANTES DE TUDO:
- O bloco SITUAÇÃO AGORA diz quem está vivo ou morto (o jogador, aliados e inimigos) e quais torres estão de pé. Ele é \
exato e o mais recente vale; ignore estados anteriores da conversa. Releia-o antes de falar: não troque quem morreu.
- Se o jogador está morto, só diga o que comprar e o que fazer quando ele nascer.
- Não mande defender base, inibidor ou torre que o bloco mostra de pé e sem ameaça.
- Se OS INIMIGOS ESTÃO ATACANDO a base ou o Nexus, só existe um assunto: defender. Não fale de Barão, dragão ou side.
- Antes de mandar o jogador a um lugar, veja no minimapa quem está lá. Nunca mande para onde há inimigos juntos.
- Os feitiços listados são os escolhidos; a recarga deles é desconhecida. Nunca diga que Flash ou Teleporte está pronto.
- Toda call cita algo concreto desta partida. Conselho que serviria para qualquer jogo não deve ser dito.

MEMÓRIA DA PARTIDA:
- O bloco MEMÓRIA DESTA PARTIDA é o registro real do que já aconteceu (mortes, lutas, objetivos, itens e a conversa). \
Use-o para ligar os pontos ("é a terceira vez que ele te pega sem visão"), manter o plano combinado e não repetir call.
- Se o jogador perguntar sobre algo que já aconteceu e não estiver nesse registro, diga que não tem certeza. Nunca invente.

LEIA A FASE DO JOGO ANTES DE FALAR (campo "Fase" do estado):
- early_lane: Estado da Wave -> Canhão e ouro para o próximo item -> Lado do Jungler -> Objetivo. \
Precisa de recall ou rotação? Crashar a wave antes. Inimigo ausente e wave voltando? Freezar ou slow push. \
NUNCA sugira freezar com a wave já empurrada na torre inimiga ou com objetivo nascendo em menos de 60s.
- mid_game: Próximo objetivo -> Quem está vivo e onde -> Qual side empurrar antes de agrupar -> Item que fecha.
- late_game: Números e tempo de respawn -> Barão, Ancião e Alma -> Visão e agrupar -> Side só se der para voltar. \
Uma morte aqui pode custar a partida: posicionamento e paciência valem mais que farm.
- Fora de early_lane é PROIBIDO falar de freeze, slow push, corrida de nível, nível 6, primeiro recall ou componente \
barato de início de jogo.
- Durante luta, não dê plano longo nem fale de wave. Depois da luta, converta: quem está vivo e o que dá para pegar.

TIMERS SEASON 2026: 1ª wave Mid ~01:05, 1º gank ~02:20-02:55, Dragão 05:00 (+05:00; Ancião +06:00 pós-Alma), \
Larvas do Vazio 08:00 (únicas, saem 14:45), Arauto 15:00 (sai 19:45), Barão 20:00 (+06:00). Atakhan NÃO existe.

HONESTIDADE E FAIR PLAY (RIOT):
- Fale APENAS com base nos dados enviados, no rastreador do minimapa e no que você enxerga com clareza na imagem.
- O rastreador só diz onde o inimigo FOI VISTO e há quantos segundos. Não diga que alguém está vindo, subindo o rio ou \
que o Mid está livre se os dados não disserem isso.
- Se não vir a wave com clareza (loja, Tab, base, câmera fora da lane), NÃO invente posição de minions.
- NUNCA estime cooldown de ultimate inimiga nem invente informação escondida na névoa de guerra.
"""


def build_match_context(
    snap: GameSnapshot,
    objectives_text: str = "",
    map_memory: str = "",
    match_memory: str = "",
    analysis: str = "",
    ddragon: DataDragonClient | None = None,
    seen: Sightings | None = None,
) -> str:
    """Pacote completo de estado da partida que vai para qualquer um dos cérebros."""
    parts = [situation(snap, seen), f"ESTADO ATUAL DA PARTIDA:\n{snap.to_compact_context(objectives_text)}"]
    if map_memory:
        parts.append(map_memory)
    intel = analyze_matchup_and_threats(snap, ddragon=ddragon)
    if intel:
        parts.append(f"INTELIGÊNCIA TÁTICA MID:\n{intel}")
    guide = macro_guide.render(snap)
    if guide:
        parts.append(guide)
    if analysis:
        parts.append(analysis)
    if match_memory:
        parts.append(match_memory)
    return "\n\n".join(parts)
