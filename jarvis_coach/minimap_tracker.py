"""Rastreador local ultraleve do minimapa a 2 FPS (sem GPU, PyTorch, OpenCV ou NumPy).

1. Operações em C do Pillow (`split`, `ImageChops`) + BFS nos pixels vermelhos acham os anéis dos
   inimigos. Quando o anel está grudado em minions ou em outro campeão, procura o círculo do
   tamanho conhecido DENTRO da mancha, em vez de confiar na caixa inteira.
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
    score: int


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
    pixels: list[int], radius: float, max_rings: int, min_share: float = 0.50
) -> list[tuple[int, int]]:
    """Acha círculos de raio conhecido dentro de uma mancha vermelha (votação tipo Hough).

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


def find_enemy_ring_candidates(
    minimap_img: Image.Image,
    known_radius: float = 0.0,
    min_diam_px: int = 6,
    max_diam_px: int = 24,
    max_candidates: int = 8,
) -> list[RingCandidate]:
    """Localiza anéis vermelhos ocos no minimapa via componentes conectados.

    `known_radius` (normalizado) é o tamanho de campeão já aprendido nesta partida (0 = ainda não).
    """
    small = minimap_img.convert("RGB").resize((GRID_SIZE, GRID_SIZE), Image.Resampling.BILINEAR)
    r, g, b = small.split()

    # Vermelho puro da borda inimiga: min(R - G, R - B) >= 65
    redness = ImageChops.darker(ImageChops.subtract(r, g), ImageChops.subtract(r, b))
    raw = redness.point(lambda v: 255 if v >= 65 else 0).tobytes()
    w = GRID_SIZE
    visited = bytearray(w * w)
    candidates: list[RingCandidate] = []
    known_px = known_radius * w

    start = raw.find(255)
    while start != -1:
        if visited[start]:
            start = raw.find(255, start + 1)
            continue
        # BFS 8-conectado apenas nos pixels vermelhos (~200-500 pixels por minimapa)
        visited[start] = 1
        pixels = [start]
        for cur in pixels:
            cy, cx = divmod(cur, w)
            for ny in range(max(0, cy - 1), min(w, cy + 2)):
                row = ny * w
                for nidx in range(row + max(0, cx - 1), row + min(w, cx + 2)):
                    if raw[nidx] and not visited[nidx]:
                        visited[nidx] = 1
                        pixels.append(nidx)
        start = raw.find(255, start + 1)

        xs = [p % w for p in pixels]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(pixels) // w, max(pixels) // w
        bw, bh = max_x - min_x + 1, max_y - min_y + 1
        if bw < min_diam_px or bh < min_diam_px:
            continue

        looks_round = max(bw, bh) <= max_diam_px and 0.75 <= bw / bh <= 1.34
        right_size = known_px <= 0 or abs((bw + bh) * 0.25 - known_px) <= max(1.0, known_px * 0.22)
        if looks_round and right_size:
            if _is_hollow(raw, len(pixels), min_x, max_x, min_y, max_y):
                candidates.append(
                    RingCandidate(
                        nx=(min_x + max_x + 1) * 0.5 / w,
                        ny=(min_y + max_y + 1) * 0.5 / w,
                        radius_norm=(bw + bh) * 0.25 / w,
                        score=min(100, len(pixels) * 2),
                    )
                )
            continue

        # Mancha irregular: minions grudados no anel, inimigos sobrepostos, aliado por cima...
        # Sem tamanho aprendido ainda, o lado menor da mancha é o melhor palpite.
        radius = known_px if known_px > 0 else min(bw, bh) * 0.5
        if radius <= max_diam_px * 0.5:
            for cx, cy in _rings_inside_blob(pixels, radius - 0.5, max_rings=5):
                candidates.append(
                    RingCandidate(nx=(cx + 0.5) / w, ny=(cy + 0.5) / w, radius_norm=radius / w, score=60)
                )

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates[:max_candidates]


def _is_hollow(raw: bytes, area: int, min_x: int, max_x: int, min_y: int, max_y: int) -> bool:
    """Anel tem miolo não vermelho (rejeita torres/pontos cheios, aceita rosto com detalhe vermelho)."""
    bw, bh = max_x - min_x + 1, max_y - min_y + 1
    if not 0.12 <= area / float(bw * bh) <= 0.86:
        return False
    mx, my = max(1, bw // 4), max(1, bh // 4)
    rows = [raw[y * GRID_SIZE + min_x + mx : y * GRID_SIZE + max_x - mx + 1] for y in range(min_y + my, max_y - my + 1)]
    total = sum(map(len, rows))
    return total > 0 and sum(row.count(255) for row in rows) / total <= 0.72


# Raio do ícone de campeão em relação ao minimapa, medido em telas reais (12 px num mapa de 162).
ICON_RADIUS = 0.074


def find_ally_rings(minimap_img: Image.Image, radius: float = ICON_RADIUS, max_rings: int = 6) -> list[RingCandidate]:
    """Anéis azuis dos aliados e do próprio jogador (a borda é a mesma, medida em (80, 160, 227)).

    O rio e as torres também são azuis, mas o rio nunca chega nesse brilho e as torres puxam para o verde.
    A cor é testada na resolução original: o anel tem 1 px e, reduzido antes, viraria cor de rio.
    """
    r, g, b = minimap_img.convert("RGB").split()
    mask = ImageChops.darker(
        ImageChops.darker(b.point(lambda v: 255 if v >= 190 else 0), g.point(lambda v: 255 if 120 <= v <= 185 else 0)),
        ImageChops.darker(
            r.point(lambda v: 255 if v <= 125 else 0),
            ImageChops.subtract(b, g).point(lambda v: 255 if v >= 45 else 0),
        ),
    )
    raw = mask.resize((GRID_SIZE, GRID_SIZE), Image.Resampling.BOX).point(lambda v: 255 if v >= 70 else 0).tobytes()
    pixels = [i for i, v in enumerate(raw) if v]
    if not pixels or len(pixels) > 1200:
        return []
    centers = _rings_inside_blob(pixels, radius * GRID_SIZE, max_rings=max_rings, min_share=0.30)
    return [RingCandidate((x + 0.5) / GRID_SIZE, (y + 0.5) / GRID_SIZE, radius, 60) for x, y in centers]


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


ALLY_EVERY_S = 1.4  # aliados não precisam do ritmo cheio: só o inimigo gera alerta de gank
NEAR_ME = 0.11  # ~1600 unidades: distância de luta ou de chegar em 2 a 3 segundos
VIEW_MAX_AGE_S = 4.0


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
        self._unnamed: list[str] = []
        self._last_ally_t = -999.0
        self._me = ""
        self._tracks: dict[str, _Track] = {}
        self._radii: deque[float] = deque(maxlen=25)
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
        rings = find_ally_rings(rgb)
        pairs = [
            (sim, idx, champ)
            for idx, ring in enumerate(rings)
            for champ, sim in self._identify(rgb, ring, templates, threshold=0.58, margin=0.05)
        ]
        found: dict[str, int] = {}
        for _, idx, champ in sorted(pairs, reverse=True):
            if champ not in found and idx not in found.values():
                found[champ] = idx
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
            classify_sr_zone(ring.nx, ring.ny, snap.me.team) for i, ring in enumerate(rings) if i not in found.values()
        ]

    def view(self, now_s: float) -> MapView:
        allies = {c: (zone, now_s - t) for c, (_, _, zone, t) in list(self._ally_pos.items()) if now_s - t <= VIEW_MAX_AGE_S}
        allies.pop(self._me, None)
        unnamed = tuple(self._unnamed) if now_s - self._last_ally_t <= VIEW_MAX_AGE_S else ()
        me = self._ally_pos.get(self._me)
        if me is None or now_s - me[3] > VIEW_MAX_AGE_S:
            return MapView(allies=allies, unnamed_allies=unnamed)
        near = tuple(
            champ
            for champ, (x, y, t) in list(self._enemy_pos.items())
            if now_s - t <= VIEW_MAX_AGE_S and math.hypot(x - me[0], y - me[1]) <= NEAR_ME
        )
        return MapView(my_zone=me[2], allies=allies, unnamed_allies=unnamed, enemies_near_me=near)

    @property
    def registered_champions(self) -> set[str]:
        return set(self._templates.keys())

    def assume_icon_radius(self, radius_norm: float) -> None:
        """Informa o tamanho do ícone sem precisar aprendê-lo (benchmark e testes)."""
        self._radii.extend([radius_norm] * 5)

    @property
    def known_radius(self) -> float:
        """Raio típico do ícone de campeão nesta partida (0 enquanto não há leituras boas)."""
        if len(self._radii) < 4:
            return 0.0
        return sorted(self._radii)[len(self._radii) // 2]

    def detect_frame(
        self,
        minimap_img: Image.Image,
        alive_enemies: set[str],
        my_team: str = "ORDER",
    ) -> list[MinimapDetection]:
        """Executa detecção invariante à escala de 1 quadro do minimapa."""
        templates = {c: v for c, v in self._templates.items() if c in alive_enemies}
        if not templates:
            return []
        rgb = minimap_img.convert("RGB")
        candidates = find_enemy_ring_candidates(rgb, known_radius=self.known_radius)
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
        threshold: float | None = None,
        margin: float | None = None,
    ) -> list[tuple[str, float]]:
        """Diz qual campeão está no anel, ou lista vazia se não há certeza suficiente."""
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
            return []  # não parece com ninguém: não gasta CPU insistindo
        if top < 0.80:
            # A grade de 96 células erra o centro em ~1px: testa em volta, só com o miolo do retrato
            half = max(3.0, r_px * 0.68)
            step = max(1.0, r_px * 0.14)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                if _score(cx + dx * step, cy + dy * step, half) >= 0.84:
                    break

        ranked = sorted(best.items(), key=itemgetter(1), reverse=True)
        champ, sim = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else -1.0
        threshold = self.similarity_threshold if threshold is None else threshold
        margin = self.similarity_margin if margin is None else margin
        if sim < threshold or sim - runner_up < margin:
            return []
        return [(champ, sim)]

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
        for det in self.detect_frame(minimap_img, alive_enemies=alive, my_team=snap.me.team):
            if det.similarity >= 0.75:
                self._radii.append(det.radius_norm)
            track = self._tracks.setdefault(det.champion, _Track())
            track.add(now_s, det.nx, det.ny, det.similarity >= 0.75, self.confirm_frames)
            if track.confirmed:
                self._last_seen[det.champion] = (det.zone, now_s)
                self._enemy_pos[det.champion] = (det.nx, det.ny, now_s)
                self.confirmed_now.append(det)

        self._me = snap.me.champion
        if self._ally_templates and now_s - self._last_ally_t >= ALLY_EVERY_S:
            self._last_ally_t = now_s
            self.locate_allies(minimap_img.convert("RGB"), snap, now_s)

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
                message = f"{det.champion} {where} agora: {opponent.champion if opponent else 'seu oponente'} está sem ajuda dele."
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
        return "MINIMAPA LOCAL. " + ". ".join(parts) if parts else ""
