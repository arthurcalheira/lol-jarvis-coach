"""Rastreador local ultraleve do minimapa a 2 FPS (sem GPU, PyTorch, OpenCV ou NumPy).

1. Operações em C do Pillow (`split`, `ImageChops`) separam a cor exata da borda (vermelha = inimigo, azul =
   aliado), e uma votação acha os círculos do tamanho do ícone de campeão, mesmo colados ou meio cobertos.
2. Compara o miolo do anel (12x12 RGB, correlação normalizada) só com os inimigos vivos, e exige
   folga sobre o segundo colocado: ping vermelho e efeito de teleporte não podem virar campeão.
3. Guarda o caminho recente de cada campeão. "Vindo para o Mid" só é dito quando a distância até o
   Mid diminuiu de verdade em vários quadros; estar no rio não basta.
4. Limita os alertas no total (não por campeão) e só fala deles na fase de rotas.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from operator import itemgetter, mul
from typing import Callable

from PIL import Image, ImageChops

from .live_api import GameSnapshot, PlayerInfo

GRID_SIZE = 96
PATCH_SIZE = 12
BASE_RADIUS = 0.33
SIDE_LANE_WIDTH = 0.12

# Segmento da lane do Mid entre as torres externas (coordenadas normalizadas do minimapa)
_MID_A = (0.36, 0.64)
_MID_B = (0.64, 0.36)


def _build_circle_mask(size: int = PATCH_SIZE) -> tuple[tuple[int, int], ...]:
    """Coordenadas (x, y) dentro do círculo central de um retrato de campeão."""
    center = (size - 1) / 2.0
    radius_sq = (size * 0.42) ** 2
    coords: list[tuple[int, int]] = []
    for y in range(size):
        for x in range(size):
            if (x - center) ** 2 + (y - center) ** 2 <= radius_sq:
                coords.append((x, y))
    return tuple(coords)


_CIRCLE_COORDS = _build_circle_mask(PATCH_SIZE)
_CIRCLE_BYTES = itemgetter(*((y * PATCH_SIZE + x) * 3 + c for x, y in _CIRCLE_COORDS for c in range(3)))


def _dot_fallback(v1: tuple[float, ...], v2: tuple[float, ...]) -> float:
    return sum(map(mul, v1, v2))


# math.sumprod (Python 3.12+) faz a conta inteira em C; no 3.11 usa a versão com map.
_dot: Callable[[tuple[float, ...], tuple[float, ...]], float] = getattr(math, "sumprod", _dot_fallback)


def normalize_vector(vals: tuple[int, ...]) -> tuple[float, ...] | None:
    """Média zero e norma 1 (None se a região é praticamente lisa)."""
    mean = sum(vals) / len(vals)
    centered = [v - mean for v in vals]
    norm = math.sqrt(_dot(centered, centered))  # type: ignore[arg-type]
    if norm < 1e-3:
        return None
    inv = 1.0 / norm
    return tuple([v * inv for v in centered])


def extract_portrait_vector(img: Image.Image) -> tuple[float, ...] | None:
    """Extrai vetor RGB normalizado (média zero, norma unitária) do interior circular 12x12."""
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    small = rgb.resize((PATCH_SIZE, PATCH_SIZE), Image.Resampling.BILINEAR)
    return normalize_vector(_CIRCLE_BYTES(small.tobytes()))


def cosine_ncc(v1: tuple[float, ...], v2: tuple[float, ...]) -> float:
    """Produto interno de dois vetores já normalizados em [-1, 1]."""
    return _dot(v1, v2)


def classify_sr_zone(nx: float, ny: float, my_team: str = "ORDER") -> str:
    """Classifica coordenadas normalizadas (nx, ny) ∈ [0..1] em zonas táticas para o Mid."""
    nx = max(0.0, min(1.0, nx))
    ny = max(0.0, min(1.0, ny))

    # Bases (canto inferior esquerdo = ORDER/Azul, canto superior direito = CHAOS/Vermelho).
    # São um arco: vão até as torres dos inibidores, não só o cantinho.
    if math.hypot(nx, 1.0 - ny) <= BASE_RADIUS:
        return "BASE_ALIADA" if my_team == "ORDER" else "BASE_INIMIGA"
    if math.hypot(1.0 - nx, ny) <= BASE_RADIUS:
        return "BASE_INIMIGA" if my_team == "ORDER" else "BASE_ALIADA"

    # Faixas laterais externas (estreitas: o Gromp fica logo ao lado e não é lane)
    if nx <= SIDE_LANE_WIDTH or ny <= SIDE_LANE_WIDTH or nx + ny <= 0.34:
        return "TOP_LANE"
    if nx >= 1.0 - SIDE_LANE_WIDTH or ny >= 1.0 - SIDE_LANE_WIDTH or nx + ny >= 1.66:
        return "BOT_LANE"

    # Faixa central do Mid (anti-diagonal nx + ny ≈ 1.0)
    if abs((nx + ny) - 1.0) <= 0.09:
        return "MID_LANE"

    # Rio (diagonal principal nx ≈ ny)
    if abs(nx - ny) <= 0.12:
        if nx < 0.5:
            return "RIO_SUPERIOR"
        return "RIO_INFERIOR"

    # Selva: a metade azul (ORDER) é a de baixo/esquerda (nx < ny) em coordenadas de imagem.
    in_order_half = nx < ny
    is_ally_jungle = in_order_half if my_team == "ORDER" else (not in_order_half)
    # Metade superior do mapa vs inferior (separada pela linha do Mid nx + ny = 1)
    is_top_side = (nx + ny) < 1.0

    if is_ally_jungle:
        return "SELVA_TOP_ALIADA" if is_top_side else "SELVA_BOT_ALIADA"
    return "SELVA_TOP_INIMIGA" if is_top_side else "SELVA_BOT_INIMIGA"


ZONE_LABELS_PT: dict[str, str] = {
    "TOP_LANE": "Top Lane",
    "MID_LANE": "Mid Lane",
    "BOT_LANE": "Bot Lane",
    "RIO_SUPERIOR": "Rio Superior",
    "RIO_INFERIOR": "Rio Inferior",
    "SELVA_TOP_ALIADA": "sua selva superior",
    "SELVA_BOT_ALIADA": "sua selva inferior",
    "SELVA_TOP_INIMIGA": "selva superior inimiga",
    "SELVA_BOT_INIMIGA": "selva inferior inimiga",
    "BASE_ALIADA": "base aliada",
    "BASE_INIMIGA": "base inimiga",
}


# Com preposição, para a frase sair em português correto ("visto na sua selva superior").
ZONE_AT_PT: dict[str, str] = {
    "TOP_LANE": "no Top",
    "MID_LANE": "no Mid",
    "BOT_LANE": "no Bot",
    "RIO_SUPERIOR": "no rio de cima",
    "RIO_INFERIOR": "no rio de baixo",
    "SELVA_TOP_ALIADA": "na sua selva de cima",
    "SELVA_BOT_ALIADA": "na sua selva de baixo",
    "SELVA_TOP_INIMIGA": "na selva de cima deles",
    "SELVA_BOT_INIMIGA": "na selva de baixo deles",
    "BASE_ALIADA": "na sua base",
    "BASE_INIMIGA": "na base deles",
}


def distance_to_mid(nx: float, ny: float) -> float:
    """Distância até a lane do Mid (segmento entre as torres externas)."""
    ax, ay = _MID_A
    dx, dy = _MID_B[0] - ax, _MID_B[1] - ay
    t = max(0.0, min(1.0, ((nx - ax) * dx + (ny - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(nx - (ax + t * dx), ny - (ay + t * dy))


@dataclass(frozen=True)
class RingCandidate:
    nx: float
    ny: float
    radius_norm: float


@dataclass(frozen=True)
class MinimapDetection:
    champion: str
    nx: float
    ny: float
    zone: str
    similarity: float
    radius_norm: float


@dataclass(frozen=True)
class MinimapAlert:
    champion: str
    role: str
    zone: str
    priority: str  # "alta" (vindo para o Mid) ou "normal" (informação)
    message: str
    game_time_s: float


def _circle_offsets(radius: float) -> tuple[tuple[int, int], ...]:
    """Pixels da borda de um círculo de raio `radius` (em células da grade)."""
    reach = int(math.ceil(radius)) + 1
    return tuple(
        (x, y)
        for y in range(-reach, reach + 1)
        for x in range(-reach, reach + 1)
        if abs(math.hypot(x, y) - radius) <= 0.5
    )


def _rings_inside_blob(
    pixels: list[int], radius: float, max_rings: int, min_share: float
) -> list[tuple[int, int]]:
    """Acha círculos de raio conhecido entre os pixels da cor da borda (votação tipo Hough).

    É o que separa o campeão dos minions encostados nele e dois inimigos colados. É também a parte
    mais cara do rastreador, por isso: grade com borda de folga (dispensa checar limites) e, a cada
    círculo achado, só desconta os votos dos pixels dele em vez de contar tudo de novo.
    """
    pad = int(math.ceil(radius)) + 1
    width = GRID_SIZE + 2 * pad
    circle = _circle_offsets(radius)
    steps = [y * width + x for x, y in circle]
    needed = min_share * len(circle)
    remaining = [(p // GRID_SIZE + pad) * width + p % GRID_SIZE + pad for p in pixels]
    votes = [0] * (width * width)
    for cur in remaining:
        for step in steps:
            votes[cur + step] += 1

    centers: list[tuple[int, int]] = []
    reach_sq = (radius + 1.3) ** 2
    while len(centers) < max_rings and len(remaining) >= needed:
        count = max(votes)
        if count < needed:
            break
        cy, cx = divmod(votes.index(count), width)
        centers.append((min(GRID_SIZE - 1, max(0, cx - pad)), min(GRID_SIZE - 1, max(0, cy - pad))))
        kept: list[int] = []
        for cur in remaining:
            if (cur % width - cx) ** 2 + (cur // width - cy) ** 2 > reach_sq:
                kept.append(cur)
            else:
                for step in steps:
                    votes[cur + step] -= 1
        if len(kept) == len(remaining):
            break
        remaining = kept
    return centers


# Raio do ícone de campeão em relação ao minimapa, medido em telas reais (12 px num mapa de 162). É fixo de
# propósito: quando era aprendido durante a partida, uma torre lida como campeão no começo ensinou o tamanho
# errado e o rastreador passou 30 minutos sem ver quase nenhum inimigo.
ICON_RADIUS = 0.074
MIN_RING_SHARE = 0.30  # fração do círculo que precisa aparecer: ícones se cobrem o tempo todo


def _find_rings(mask: Image.Image, radius: float, max_rings: int) -> list[RingCandidate]:
    """Círculos do tamanho do ícone numa máscara de cor em resolução original.

    A cor é separada antes de reduzir: a borda tem 1 px e, reduzida primeiro, se misturaria com o fundo.
    """
    raw = mask.resize((GRID_SIZE, GRID_SIZE), Image.Resampling.BOX).point(lambda v: 255 if v >= 70 else 0).tobytes()
    pixels = [i for i, v in enumerate(raw) if v]
    if not pixels or len(pixels) > 1600:
        return []
    centers = _rings_inside_blob(pixels, radius * GRID_SIZE, max_rings, MIN_RING_SHARE)
    return [RingCandidate((x + 0.5) / GRID_SIZE, (y + 0.5) / GRID_SIZE, radius) for x, y in centers]


def find_enemy_rings(minimap_img: Image.Image, radius: float = ICON_RADIUS, max_rings: int = 9) -> list[RingCandidate]:
    """Anéis vermelhos dos inimigos (borda medida em (228, 61, 50)). Torres e minions são pequenos demais."""
    r, g, b = minimap_img.convert("RGB").split()
    redness = ImageChops.darker(ImageChops.subtract(r, g), ImageChops.subtract(r, b))
    mask = ImageChops.darker(redness.point(lambda v: 255 if v >= 120 else 0), r.point(lambda v: 255 if v >= 185 else 0))
    return _find_rings(mask, radius, max_rings)


def find_ally_rings(minimap_img: Image.Image, radius: float = ICON_RADIUS, max_rings: int = 6) -> list[RingCandidate]:
    """Anéis azuis dos aliados e do próprio jogador (a borda é a mesma, medida em (80, 160, 227)).

    O rio e as torres também são azuis, mas o rio nunca chega nesse brilho e as torres puxam para o verde.
    """
    r, g, b = minimap_img.convert("RGB").split()
    mask = ImageChops.darker(
        ImageChops.darker(b.point(lambda v: 255 if v >= 190 else 0), g.point(lambda v: 255 if 120 <= v <= 185 else 0)),
        ImageChops.darker(
            r.point(lambda v: 255 if v <= 125 else 0),
            ImageChops.subtract(b, g).point(lambda v: 255 if v >= 45 else 0),
        ),
    )
    return _find_rings(mask, radius, max_rings)


# Retângulo branco que mostra o que a câmera enxerga, em fração do minimapa (47 x 28 px num mapa de 162)
CAMERA_W, CAMERA_H = 0.290, 0.170


def split_camera(rgb: Image.Image) -> tuple[Image.Image, tuple[float, float] | None]:
    """Devolve o minimapa sem o retângulo da câmera e o centro dele (None se não apareceu).

    As linhas brancas passam por cima do retrato e sozinhas derrubavam o reconhecimento; e o jogador
    quase sempre está perto do centro da câmera, o que ajuda a achá-lo quando outro ícone o cobre.
    """
    w, h = rgb.size
    r, g, b = rgb.split()
    white = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda v: 255 if v >= 225 else 0)
    box_w, box_h = CAMERA_W * w, CAMERA_H * h
    rows = white.resize((1, h), Image.Resampling.BOX).tobytes()
    ys = [y for y, v in enumerate(rows) if v / 255 * w >= box_w * 0.5]
    if not ys:
        return rgb, None
    top, bottom = ys[0], ys[-1]
    cols = white.crop((0, top, w, bottom + 1)).resize((w, 1), Image.Resampling.BOX).tobytes()
    xs = [x for x, v in enumerate(cols) if v >= 160] if bottom - top >= box_h * 0.3 else []
    if not xs or xs[-1] - xs[0] > box_w * 1.15 or bottom - top > box_h * 1.15:
        return rgb, None

    clean = rgb.copy()
    span = (max(0, xs[0] - round(box_w)), min(w, xs[-1] + round(box_w) + 1))
    for y in ys:  # cada linha branca vira cópia da linha limpa mais próxima
        source = next((c for d in (1, -1, 2, -2, 3, -3) if 0 <= (c := y + d) < h and c not in ys), None)
        if source is not None:
            clean.paste(rgb.crop((span[0], source, span[1], source + 1)), (span[0], y))
    for x in xs:
        source = next((c for d in (1, -1, 2, -2, 3, -3) if 0 <= (c := x + d) < w and c not in xs), None)
        if source is not None:
            clean.paste(clean.crop((source, top, source + 1, bottom + 1)), (x, top))

    # Na beira do mapa um lado some: o centro sai do lado que ficou.
    def _center(low: float, high: float, size: float, limit: int) -> float:
        if high - low >= size * 0.8:
            return (low + high) / 2
        return high - size / 2 if low < limit / 2 else low + size / 2

    return clean, (_center(xs[0], xs[-1], box_w, w) / w, _center(top, bottom, box_h, h) / h)


class _Track:
    """Caminho recente de um campeão no minimapa."""

    __slots__ = ("points", "streak", "confirmed")

    def __init__(self) -> None:
        self.points: deque[tuple[float, float, float]] = deque(maxlen=60)  # (t, nx, ny)
        self.streak = 0
        self.confirmed = False

    def add(self, now_s: float, nx: float, ny: float, strong: bool, confirm_frames: int) -> None:
        if self.points:
            t0, x0, y0 = self.points[-1]
            dt = now_s - t0
            # Andar cobre ~0,03 do mapa por segundo. Salto maior é teleporte, recall ou leitura
            # errada: recomeça o caminho e precisa ser confirmado de novo.
            if dt > MAX_GAP_S or math.hypot(nx - x0, ny - y0) > 0.05 + 0.06 * max(0.0, dt):
                self.points.clear()
                self.streak = 0
                self.confirmed = False
        self.points.append((now_s, nx, ny))
        self.streak += 1
        if self.streak >= (confirm_frames if strong else confirm_frames + 1):
            self.confirmed = True

    def mid_progress(self, now_s: float, window_s: float = 3.2) -> tuple[float, float, float]:
        """(quanto se aproximou do Mid, duração observada, distância atual). Negativo = se afastando."""
        recent = [p for p in self.points if now_s - p[0] <= window_s]
        if len(recent) < 3:
            return 0.0, 0.0, 1.0
        dists = [distance_to_mid(x, y) for _, x, y in recent]
        half = len(dists) // 2
        net = dists[0] - dists[-1]
        # A segunda metade do caminho também precisa ir na mesma direção (não pode ter dado meia-volta).
        if net > 0 and dists[half] - dists[-1] <= 0:
            net = 0.0
        return net, recent[-1][0] - recent[0][0], dists[-1]


MAX_GAP_S = 1.6  # some por até ~3 quadros (sobreposição, piscada) sem perder o caminho
VISIBLE_NOW_S = 1.6


@dataclass(frozen=True)
class MapView:
    """Quem está onde neste instante, só com o que o minimapa mostrou."""

    my_zone: str = ""  # "" = o próprio ícone não foi achado há pouco
    allies: dict[str, tuple[str, float]] = field(default_factory=dict)  # campeão -> (zona, há quantos segundos)
    unnamed_allies: tuple[str, ...] = ()  # zonas de aliados vistos cujo retrato estava coberto
    enemies_near_me: tuple[str, ...] = ()


@dataclass(frozen=True)
class MapFight:
    """Teamfight que o minimapa mostra: dois ou mais de cada lado juntos."""

    zone: str
    allies: tuple[str, ...]  # inclui o jogador se ele estiver nela
    enemies: tuple[str, ...]
    player_in: bool
    distance: float  # do jogador até a luta, em fração do mapa (9 = posição dele desconhecida)


FIGHT_RADIUS = 0.13  # ~1900 unidades
FIGHT_MIN_PLAYERS = 5  # 2 contra 2 é rota do bot, não teamfight
ALLY_EVERY_S = 1.4  # aliados não precisam do ritmo cheio: só o inimigo gera alerta de gank
NEAR_ME = 0.11  # ~1600 unidades: distância de luta ou de chegar em 2 a 3 segundos
VIEW_MAX_AGE_S = 4.0
CAMERA_NEAR = 0.10  # nas telas reais o jogador ficou a até 0,08 do centro da câmera
CAMERA_BONUS = 0.20


class MinimapTracker:
    """Rastreia os 5 campeões inimigos no minimapa com direção de movimento e alertas para o Mid."""

    def __init__(
        self,
        similarity_threshold: float = 0.62,
        similarity_margin: float = 0.08,
        confirm_frames: int = 2,
        urgent_gap_s: float = 14.0,
        info_gap_s: float = 45.0,
        champion_cooldown_s: float = 30.0,
        info_cooldown_s: float = 75.0,
    ) -> None:
        self.similarity_threshold = similarity_threshold
        self.similarity_margin = similarity_margin
        self.confirm_frames = confirm_frames
        self.urgent_gap_s = urgent_gap_s
        self.info_gap_s = info_gap_s
        self.champion_cooldown_s = champion_cooldown_s
        self.info_cooldown_s = info_cooldown_s
        self._templates: dict[str, tuple[float, ...]] = {}
        self._ally_templates: dict[str, tuple[float, ...]] = {}
        self.reset()

    def reset(self) -> None:
        self._templates = {}
        self._ally_templates = {}
        self._ally_pos: dict[str, tuple[float, float, str, float]] = {}  # campeão -> (nx, ny, zona, t)
        self._enemy_pos: dict[str, tuple[float, float, float]] = {}
        self._unnamed: list[tuple[float, float, str]] = []  # (nx, ny, zona)
        self._last_ally_t = -999.0
        self._me = ""
        self._team = "ORDER"
        self._camera: tuple[float, float] | None = None  # centro do que o jogador está vendo
        self._tracks: dict[str, _Track] = {}
        self._last_seen: dict[str, tuple[str, float]] = {}  # champ -> (zone, t)
        self._last_alert_t = -999.0
        self._champ_alert_t: dict[tuple[str, str], float] = {}
        self._last_t = -1.0
        self.confirmed_now: list[MinimapDetection] = []

    def register_enemy_icon(self, champion: str, icon_img: Image.Image) -> bool:
        """Registra o template normalizado de um campeão inimigo da partida atual."""
        vec = extract_portrait_vector(icon_img)
        if vec is None:
            return False
        self._templates[champion] = vec
        return True

    def register_ally_icon(self, champion: str, icon_img: Image.Image) -> bool:
        """Template de um aliado ou do próprio jogador."""
        vec = extract_portrait_vector(icon_img)
        if vec is None:
            return False
        self._ally_templates[champion] = vec
        return True

    def locate_allies(self, rgb: Image.Image, snap: GameSnapshot, now_s: float) -> None:
        """Acha aliados e o jogador. Quem o retrato não decide é resolvido por continuidade ou por exclusão."""
        alive = {p.champion for p in snap.allies if not p.is_dead}
        for champ in [c for c in self._ally_pos if c not in alive]:
            self._ally_pos.pop(champ, None)
        templates = {c: v for c, v in self._ally_templates.items() if c in alive}
        if not templates:
            return
        me = snap.me.champion
        rings = find_ally_rings(rgb)
        in_view = [self._camera_distance(ring) for ring in rings]
        table = [self._similarities(rgb, ring, templates) for ring in rings]
        for idx, sims in enumerate(table):
            if me in sims and in_view[idx] <= CAMERA_NEAR:
                sims[me] += CAMERA_BONUS
        found = self._match_allies(table, in_view, me)
        if me in alive and me not in found:
            # Ícone do jogador coberto por outro: quem está no centro da câmera e não é mais ninguém é ele.
            left = [i for i in range(len(rings)) if i not in found.values() and in_view[i] <= CAMERA_NEAR]
            if left:
                found[me] = min(left, key=in_view.__getitem__)
        # O retrato falha quando outro ícone ou o retângulo da câmera cobre parte dele: segue o caminho.
        for idx, ring in enumerate(rings):
            if idx in found.values():
                continue
            close = [
                (math.hypot(ring.nx - x, ring.ny - y), champ)
                for champ, (x, y, _, t) in self._ally_pos.items()
                if champ not in found and math.hypot(ring.nx - x, ring.ny - y) <= 0.03 + 0.04 * min(4.0, now_s - t)
            ]
            if close:
                found[min(close)[1]] = idx
        missing = [c for c in alive if c not in found]
        loose = [i for i in range(len(rings)) if i not in found.values()]
        if len(missing) == 1 and len(loose) == 1:
            found[missing[0]] = loose[0]
        for champ, idx in found.items():
            ring = rings[idx]
            self._ally_pos[champ] = (ring.nx, ring.ny, classify_sr_zone(ring.nx, ring.ny, snap.me.team), now_s)
        self._unnamed = [
            (ring.nx, ring.ny, classify_sr_zone(ring.nx, ring.ny, snap.me.team))
            for i, ring in enumerate(rings)
            if i not in found.values()
        ]

    def _camera_distance(self, ring: RingCandidate) -> float:
        if self._camera is None:
            return 9.0
        # A câmera centraliza o campeão um pouco abaixo do meio do retângulo.
        return math.hypot(ring.nx - self._camera[0], ring.ny - self._camera[1] - 0.025)

    @staticmethod
    def _match_allies(table: list[dict[str, float]], in_view: list[float], me: str) -> dict[str, int]:
        """Um campeão por anel, do mais claro para o mais duvidoso: cada certeza tira um nome da disputa."""
        found: dict[str, int] = {}
        order = sorted(range(len(table)), key=lambda i: max(table[i].values(), default=-1.0), reverse=True)
        for idx in order:
            ranked = sorted(((sim, c) for c, sim in table[idx].items() if c not in found), reverse=True)
            if not ranked:
                continue
            sim, champ = ranked[0]
            runner_up = ranked[1][0] if len(ranked) > 1 else -1.0
            needed = 0.75 if champ == me and 0.25 < in_view[idx] < 9.0 else 0.58  # longe da câmera, só com certeza
            if sim >= needed and sim - runner_up >= 0.05:
                found[champ] = idx
        return found

    def view(self, now_s: float) -> MapView:
        allies = {c: (zone, now_s - t) for c, (_, _, zone, t) in list(self._ally_pos.items()) if now_s - t <= VIEW_MAX_AGE_S}
        allies.pop(self._me, None)
        unnamed = tuple(zone for _, _, zone in self._unnamed) if now_s - self._last_ally_t <= VIEW_MAX_AGE_S else ()
        me = self._ally_pos.get(self._me)
        if me is None or now_s - me[3] > VIEW_MAX_AGE_S:
            return MapView(allies=allies, unnamed_allies=unnamed)
        near = tuple(
            champ
            for champ, (x, y, t) in list(self._enemy_pos.items())
            if now_s - t <= VIEW_MAX_AGE_S and math.hypot(x - me[0], y - me[1]) <= NEAR_ME
        )
        return MapView(my_zone=me[2], allies=allies, unnamed_allies=unnamed, enemies_near_me=near)

    def fight(self, now_s: float, my_team: str) -> MapFight | None:
        """Maior aglomeração com pelo menos dois de cada lado, só com quem está visível agora."""
        enemies = [(c, x, y) for c, (x, y, t) in list(self._enemy_pos.items()) if now_s - t <= 2.5]
        if len(enemies) < 2:
            return None
        allies = [(c, x, y) for c, (x, y, _, t) in list(self._ally_pos.items()) if now_s - t <= 3.0]
        if now_s - self._last_ally_t <= 3.0:
            allies += [("aliado", x, y) for x, y, _ in list(self._unnamed)]
        best: MapFight | None = None
        me = next(((x, y) for c, x, y in allies if c == self._me), None)
        for _, sx, sy in enemies:
            foes = [e for e in enemies if math.hypot(e[1] - sx, e[2] - sy) <= FIGHT_RADIUS]
            cx, cy = sum(e[1] for e in foes) / len(foes), sum(e[2] for e in foes) / len(foes)
            friends = [a for a in allies if math.hypot(a[1] - cx, a[2] - cy) <= FIGHT_RADIUS]
            total = len(foes) + len(friends)
            if len(foes) < 2 or len(friends) < 2 or total < FIGHT_MIN_PLAYERS:
                continue
            if best is None or total > len(best.allies) + len(best.enemies):
                best = MapFight(
                    zone=classify_sr_zone(cx, cy, my_team),
                    allies=tuple(a[0] for a in friends),
                    enemies=tuple(e[0] for e in foes),
                    player_in=any(a[0] == self._me for a in friends),
                    distance=math.hypot(me[0] - cx, me[1] - cy) if me is not None else 9.0,
                )
        return best

    @property
    def registered_champions(self) -> set[str]:
        return set(self._templates.keys())

    def detect_frame(
        self,
        minimap_img: Image.Image,
        alive_enemies: set[str],
        my_team: str = "ORDER",
    ) -> list[MinimapDetection]:
        """Quem está visível neste quadro do minimapa."""
        templates = {c: v for c, v in self._templates.items() if c in alive_enemies}
        if not templates:
            return []
        rgb = minimap_img.convert("RGB")
        candidates = find_enemy_rings(rgb)
        pairs: list[tuple[float, int, str]] = []
        for idx, cand in enumerate(candidates):
            pairs.extend((sim, idx, champ) for champ, sim in self._identify(rgb, cand, templates))

        # Atribuição gulosa 1-para-1 (cada campeão só existe em 1 lugar ao mesmo tempo)
        pairs.sort(reverse=True)
        used_champs: set[str] = set()
        used_cands: set[int] = set()
        detections: list[MinimapDetection] = []
        for sim, idx, champ in pairs:
            if champ in used_champs or idx in used_cands:
                continue
            used_champs.add(champ)
            used_cands.add(idx)
            cand = candidates[idx]
            detections.append(
                MinimapDetection(
                    champion=champ,
                    nx=cand.nx,
                    ny=cand.ny,
                    zone=classify_sr_zone(cand.nx, cand.ny, my_team=my_team),
                    similarity=sim,
                    radius_norm=cand.radius_norm,
                )
            )
        return detections

    def _identify(
        self,
        rgb: Image.Image,
        cand: RingCandidate,
        templates: dict[str, tuple[float, ...]],
    ) -> list[tuple[str, float]]:
        """Diz qual campeão está no anel, ou lista vazia se não há certeza suficiente."""
        ranked = sorted(self._similarities(rgb, cand, templates).items(), key=itemgetter(1), reverse=True)
        if not ranked:
            return []
        champ, sim = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else -1.0
        if sim < self.similarity_threshold or sim - runner_up < self.similarity_margin:
            return []
        return [(champ, sim)]

    @staticmethod
    def _similarities(
        rgb: Image.Image, cand: RingCandidate, templates: dict[str, tuple[float, ...]]
    ) -> dict[str, float]:
        """Quanto o miolo do anel parece com cada retrato (vazio se não parece com nenhum)."""
        mw, mh = rgb.size
        r_px = cand.radius_norm * min(mw, mh)
        best: dict[str, float] = {}

        def _score(px: float, py: float, half: float) -> float:
            # `box` com reamostragem direta: recorta e reduz em uma operação só, com precisão de subpixel
            box = (max(0.0, px - half), max(0.0, py - half), min(float(mw), px + half), min(float(mh), py + half))
            if box[2] - box[0] < 4 or box[3] - box[1] < 4:
                return -1.0
            patch = rgb.resize((PATCH_SIZE, PATCH_SIZE), Image.Resampling.BILINEAR, box=box)
            vec = normalize_vector(_CIRCLE_BYTES(patch.tobytes()))
            if vec is None:
                return -1.0
            top = -1.0
            for champ, tmpl in templates.items():
                sim = _dot(vec, tmpl)
                if sim > best.get(champ, -1.0):
                    best[champ] = sim
                top = max(top, sim)
            return top

        cx, cy = cand.nx * mw, cand.ny * mh
        top = max(_score(cx, cy, max(3.0, r_px * f)) for f in (0.64, 0.80))
        if top < 0.10:
            return {}  # não parece com ninguém: não gasta CPU insistindo
        if top < 0.80:
            # A grade de 96 células erra o centro em ~1px: testa em volta, só com o miolo do retrato
            half = max(3.0, r_px * 0.68)
            step = max(1.0, r_px * 0.14)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                if _score(cx + dx * step, cy + dy * step, half) >= 0.84:
                    break

        return best

    def update(
        self,
        minimap_img: Image.Image,
        snap: GameSnapshot,
        now_s: float | None = None,
        can_alert: Callable[[str], bool] = lambda _priority: True,
    ) -> list[MinimapAlert]:
        """Atualiza os caminhos e devolve no máximo um alerta.

        `now_s` é o relógio do jogo NESTE quadro. O snapshot só muda a cada ~1s, então usar o
        tempo dele faria vários quadros parecerem simultâneos e estragaria a medida de velocidade.
        `can_alert(prioridade)` diz se dá para falar agora; se não der, nenhum intervalo é gasto.
        """
        now_s = max(self._last_t, snap.game_time_s if now_s is None else now_s)
        self._last_t = now_s
        for enemy in snap.enemies:
            if enemy.is_dead:
                self._tracks.pop(enemy.champion, None)
                self._last_seen.pop(enemy.champion, None)
                self._enemy_pos.pop(enemy.champion, None)

        alive = {e.champion for e in snap.enemies if not e.is_dead}
        self.confirmed_now = []
        clean, self._camera = split_camera(minimap_img.convert("RGB"))
        for det in self.detect_frame(clean, alive_enemies=alive, my_team=snap.me.team):
            track = self._tracks.setdefault(det.champion, _Track())
            track.add(now_s, det.nx, det.ny, det.similarity >= 0.75, self.confirm_frames)
            if track.confirmed:
                self._last_seen[det.champion] = (det.zone, now_s)
                self._enemy_pos[det.champion] = (det.nx, det.ny, now_s)
                self.confirmed_now.append(det)

        self._me, self._team = snap.me.champion, snap.me.team
        if self._ally_templates and now_s - self._last_ally_t >= ALLY_EVERY_S:
            self._last_ally_t = now_s
            self.locate_allies(clean, snap, now_s)

        alert = self._next_alert(snap, now_s, can_alert)
        return [alert] if alert is not None else []

    # ------------------------------------------------------------------
    # Alertas
    # ------------------------------------------------------------------
    def _next_alert(
        self, snap: GameSnapshot, now_s: float, can_alert: Callable[[str], bool]
    ) -> MinimapAlert | None:
        # Fora da fase de rotas (ou fora do Mid) "vindo para o Mid" não quer dizer nada para o jogador.
        if snap.phase != "early_lane" or not snap.is_summoners_rift or snap.me.is_dead:
            return None
        if snap.me.position not in {"MID", ""}:
            return None

        players = {e.champion: e for e in snap.enemies}
        jungler = snap.enemy_jungler.champion if snap.enemy_jungler else ""
        opponent = snap.lane_opponent.champion if snap.lane_opponent else ""

        coming: list[tuple[float, MinimapDetection]] = []
        for det in self.confirmed_now:
            if det.champion == opponent or det.zone == "MID_LANE":
                continue
            # Farmar indo de um acampamento a outro também aproxima do Mid: só conta quando ele sai de casa.
            if det.zone in {"SELVA_TOP_INIMIGA", "SELVA_BOT_INIMIGA", "BASE_INIMIGA"}:
                continue
            net, span, dist = self._tracks[det.champion].mid_progress(now_s)
            is_jg = det.champion == jungler
            min_net, max_dist = (0.026, 0.28) if is_jg else (0.045, 0.24)
            if span >= 0.9 and net >= min_net and net / span >= 0.012 and dist <= max_dist:
                coming.append((dist, det))
        if coming:
            return self._coming_alert(sorted(coming, key=itemgetter(0)), players, now_s, can_alert)

        for det in self.confirmed_now:
            if det.champion == jungler:
                return self._jungler_info(det, snap.lane_opponent, now_s, can_alert)
        return None

    def _coming_alert(
        self,
        coming: list[tuple[float, MinimapDetection]],
        players: dict[str, PlayerInfo],
        now_s: float,
        can_alert: Callable[[str], bool],
    ) -> MinimapAlert | None:
        first = coming[0][1]
        if now_s - self._last_alert_t < self.urgent_gap_s:
            return None
        if now_s - self._champ_alert_t.get((first.champion, "alta"), -999.0) < self.champion_cooldown_s:
            return None
        if not can_alert("alta"):
            return None
        names = " e ".join(det.champion for _, det in coming[:2])
        verb = "vindo" if len(coming) == 1 else "vindo juntos"
        from_top = first.nx + first.ny < 1.0
        self._last_alert_t = now_s
        for _, det in coming:
            self._champ_alert_t[(det.champion, "alta")] = now_s
        return MinimapAlert(
            champion=first.champion,
            role=players[first.champion].position,
            zone=first.zone,
            priority="alta",
            message=(
                f"{names} {verb} pro Mid pelo lado de {'cima' if from_top else 'baixo'}. "
                f"Recua e joga pro lado de {'baixo' if from_top else 'cima'}."
            ),
            game_time_s=now_s,
        )

    def _jungler_info(
        self,
        det: MinimapDetection,
        opponent: PlayerInfo | None,
        now_s: float,
        can_alert: Callable[[str], bool],
    ) -> MinimapAlert | None:
        """Informação (sem urgência) de onde o jungler está, sem prometer o que não dá para ver."""
        if det.zone not in {"TOP_LANE", "BOT_LANE", "SELVA_TOP_ALIADA", "SELVA_BOT_ALIADA"}:
            return None
        if now_s - self._last_alert_t < self.info_gap_s:
            return None
        if now_s - self._champ_alert_t.get((det.champion, "normal"), -999.0) < self.info_cooldown_s:
            return None
        if not can_alert("normal"):
            return None
        where = ZONE_AT_PT[det.zone]
        if det.zone in {"TOP_LANE", "BOT_LANE"}:
            # "Mid livre" só com o oponente morto, que é um fato da API. Não ver ninguém não prova nada.
            if opponent is not None and opponent.is_dead:
                message = f"{det.champion} {where} e {opponent.champion} morto. Mid livre, empurra a wave."
            else:
                message = f"{det.champion} {where} agora: {opponent.champion if opponent else 'seu oponente'} está sem ajuda do jungler."
        else:
            message = f"{det.champion} {where}. Cuidado com esse lado."
        self._last_alert_t = now_s
        self._champ_alert_t[(det.champion, "normal")] = now_s
        return MinimapAlert(
            champion=det.champion, role="JUNGLE", zone=det.zone, priority="normal", message=message, game_time_s=now_s
        )

    def sightings(self, now_s: float) -> dict[str, tuple[str, float]]:
        """champion -> (zona, há quantos segundos foi visto)."""
        return {champ: (zone, max(0.0, now_s - t)) for champ, (zone, t) in list(self._last_seen.items())}

    def format_map_memory(self, now_s: float, max_age_s: float = 90.0) -> str:
        """Últimas aparições no minimapa (com direção, quando há) para enriquecer os prompts da IA."""
        items: list[str] = []
        for champ, (zone, seen_t) in sorted(list(self._last_seen.items()), key=lambda kv: kv[1][1], reverse=True):
            age = max(0.0, now_s - seen_t)
            if age > max_age_s:
                continue
            label = ZONE_LABELS_PT.get(zone, zone)
            if age > VISIBLE_NOW_S + 1.0:
                items.append(f"{champ}: {label} (visto há {int(age)}s)")
                continue
            track = self._tracks.get(champ)
            net, span, _ = track.mid_progress(now_s) if track is not None else (0.0, 0.0, 1.0)
            moving = "" if span < 0.9 or abs(net) < 0.026 else (", indo pro Mid" if net > 0 else ", se afastando do Mid")
            items.append(f"{champ}: {label} (visível agora{moving})")
        view = self.view(now_s)
        parts = []
        if view.my_zone:
            parts.append(f"O JOGADOR está em: {ZONE_LABELS_PT.get(view.my_zone, view.my_zone)}")
        if view.enemies_near_me:
            parts.append(f"Inimigos PERTO do jogador agora: {', '.join(view.enemies_near_me)}")
        allies = [f"{c} em {ZONE_LABELS_PT.get(zone, zone)}" for c, (zone, _) in sorted(view.allies.items())]
        allies += [f"um aliado não identificado em {ZONE_LABELS_PT.get(zone, zone)}" for zone in view.unnamed_allies]
        if allies:
            parts.append(f"Aliados: {', '.join(allies)} (quem falta na lista pode só não ter sido reconhecido)")
        if items:
            parts.append("Inimigos (últimas aparições; quem não está aqui não foi visto): " + " | ".join(items[:5]))
        fight = self.fight(now_s, self._team)
        if fight is not None:
            where = ZONE_LABELS_PT.get(fight.zone, fight.zone)
            parts.insert(0, f"TEAMFIGHT AGORA em {where}: {len(fight.allies)} aliados contra {len(fight.enemies)} inimigos"
                            f" ({'o jogador está nela' if fight.player_in else 'o jogador NÃO está nela'})")
        return "MINIMAPA LOCAL. " + ". ".join(parts) if parts else ""
