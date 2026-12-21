"""Rastreador local ultraleve do minimapa a 2 FPS (<2 ms por quadro, <0,5% CPU).

Resolve o ponto cego entre check-ins sem precisar de GPU, PyTorch, OpenCV ou NumPy:
1. Usa operações em velocidade C do Pillow (`split`, `ImageChops`) + busca BFS 8-conectada
   nos pixels vermelhos para detectar anéis vermelhos ocos em qualquer escala de HUD, separando
   inclusive ganks duplos colados e rejeitando minions sólidos e torres.
2. Compara o interior circular (12x12 RGB) via Correlação Cruzada Normalizada (NCC) apenas
   contra os 5 campeões inimigos vivos da partida atual (ícones oficiais do Data Dragon).
3. Exige confirmação temporal (>= 2 quadros consecutivos) para eliminar ruído/pings.
4. Classifica a zona exata de Summoner's Rift e gera alertas táticos imediatos para o Mid!
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageChops

from .live_api import GameSnapshot

GRID_SIZE = 96
PATCH_SIZE = 12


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


def extract_portrait_vector(img: Image.Image) -> tuple[float, ...] | None:
    """Extrai vetor RGB normalizado (média zero, norma unitária) do interior circular 12x12."""
    resized = img.convert("RGB").resize((PATCH_SIZE, PATCH_SIZE), Image.Resampling.BILINEAR)
    px = resized.load()
    if px is None:
        return None
    vals: list[float] = []
    for x, y in _CIRCLE_COORDS:
        r, g, b = px[x, y]
        vals.append(float(r))
        vals.append(float(g))
        vals.append(float(b))

    n = len(vals)
    if n == 0:
        return None
    mean = sum(vals) / n
    centered = [v - mean for v in vals]
    norm = math.sqrt(sum(v * v for v in centered))
    if norm < 1e-3:
        return None
    inv = 1.0 / norm
    return tuple(v * inv for v in centered)


def cosine_ncc(v1: tuple[float, ...], v2: tuple[float, ...]) -> float:
    """Produto interno de dois vetores já normalizados em [-1, 1]."""
    return sum(a * b for a, b in zip(v1, v2))


def classify_sr_zone(nx: float, ny: float, my_team: str = "ORDER") -> str:
    """Classifica coordenadas normalizadas (nx, ny) ∈ [0..1] em zonas táticas para o Mid."""
    nx = max(0.0, min(1.0, nx))
    ny = max(0.0, min(1.0, ny))

    # Bases (canto inferior esquerdo = ORDER/Azul, canto superior direito = CHAOS/Vermelho)
    if nx <= 0.18 and ny >= 0.82:
        return "BASE_ALIADA" if my_team == "ORDER" else "BASE_INIMIGA"
    if nx >= 0.82 and ny <= 0.18:
        return "BASE_INIMIGA" if my_team == "ORDER" else "BASE_ALIADA"

    # Faixas laterais externas
    if ny <= 0.18 or nx <= 0.18:
        return "TOP_LANE"
    if ny >= 0.82 or nx >= 0.82:
        return "BOT_LANE"

    # Faixa central do Mid (anti-diagonal nx + ny ≈ 1.0)
    if abs((nx + ny) - 1.0) <= 0.11 and 0.25 <= nx <= 0.75:
        return "MID_LANE"

    # Rio (diagonal principal nx ≈ ny)
    if abs(nx - ny) <= 0.12:
        if nx < 0.5:
            return "RIO_SUPERIOR"
        return "RIO_INFERIOR"

    # Quadrantes da selva: (nx + ny < 1) = metade azul (baixo/esquerda? não: x pequeno e y pequeno = topo-esquerda!)
    # Em coordenadas de imagem (0,0 = topo-esquerda, 1,1 = baixo-direita):
    # - Top-esquerda (nx pequeno, ny pequeno) = Top Lane
    # - Baixo-esquerda (nx pequeno, ny grande) = Base Azul (ORDER)
    # - Top-direita (nx grande, ny pequeno) = Base Vermelha (CHAOS)
    # - Baixo-direita (nx grande, ny grande) = Bot Lane
    # Portanto:
    # - Metade Azul (ORDER): nx < ny  (triângulo inferior-esquerdo)
    # - Metade Vermelha (CHAOS): nx > ny (triângulo superior-direito)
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


@dataclass(frozen=True)
class RingCandidate:
    nx: float
    ny: float
    radius_norm: float
    score: int
    gx: int
    gy: int


@dataclass(frozen=True)
class MinimapDetection:
    champion: str
    nx: float
    ny: float
    zone: str
    similarity: float
    ring_score: int


@dataclass(frozen=True)
class MinimapAlert:
    champion: str
    role: str
    zone: str
    priority: str  # "alta" ou "normal"
    message: str
    game_time_s: float


def find_enemy_ring_candidates(
    minimap_img: Image.Image,
    min_diam_px: int = 6,
    max_diam_px: int = 24,
    max_candidates: int = 8,
) -> list[RingCandidate]:
    """Localiza anéis vermelhos ocos no minimapa via componentes conectados (~1,5 ms).

    Mede automaticamente centro exato e raio real de cada anel vermelho (invariante à escala
    de HUD do LoL), rejeitando minions sólidos (pequenos) e torres/pontos sólidos (não ocos).
    """
    small = minimap_img.convert("RGB").resize((GRID_SIZE, GRID_SIZE), Image.Resampling.BILINEAR)
    r, g, b = small.split()

    # Vermelho puro da borda inimiga: min(R - G, R - B) >= 65
    redness = ImageChops.darker(ImageChops.subtract(r, g), ImageChops.subtract(r, b))
    red_bin = redness.point(lambda v: 255 if v >= 65 else 0)

    raw = red_bin.tobytes()
    w = GRID_SIZE
    visited = bytearray(w * w)
    candidates: list[RingCandidate] = []

    for idx, val in enumerate(raw):
        if val == 0 or visited[idx]:
            continue
        # BFS 8-conectado apenas nos pixels vermelhos (~200-500 pixels por minimapa)
        stack = [idx]
        visited[idx] = 1
        area = 0
        min_x = w
        max_x = 0
        min_y = w
        max_y = 0

        while stack:
            cur = stack.pop()
            area += 1
            cy, cx = divmod(cur, w)
            if cx < min_x:
                min_x = cx
            if cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            if cy > max_y:
                max_y = cy

            y0 = max(0, cy - 1)
            y1 = min(w - 1, cy + 1)
            x0 = max(0, cx - 1)
            x1 = min(w - 1, cx + 1)
            for ny in range(y0, y1 + 1):
                row = ny * w
                for nx in range(x0, x1 + 1):
                    nidx = row + nx
                    if raw[nidx] and not visited[nidx]:
                        visited[nidx] = 1
                        stack.append(nidx)

        bw = max_x - min_x + 1
        bh = max_y - min_y + 1
        if bw < min_diam_px or bh < min_diam_px:
            continue

        # Caso especial: 2 inimigos colados (gank duplo Jungle + Suporte) formam um blob alongado!
        aspect = bw / float(bh)
        if bw > max_diam_px or bh > max_diam_px or not (0.70 <= aspect <= 1.43):
            if (
                min_diam_px <= min(bw, bh) <= max_diam_px
                and max_diam_px * 0.5 <= max(bw, bh) <= max_diam_px * 2.0
                and (1.45 <= aspect <= 2.45 or 0.41 <= aspect <= 0.69)
            ):
                # Divide em 2 centros ao longo do eixo maior para detectar ambos os inimigos!
                if bw > bh:
                    r_norm = (bh * 0.5) / GRID_SIZE
                    sub_centers = [
                        ((min_x + bh * 0.5), (min_y + max_y + 1) * 0.5),
                        ((max_x + 1 - bh * 0.5), (min_y + max_y + 1) * 0.5),
                    ]
                else:
                    r_norm = (bw * 0.5) / GRID_SIZE
                    sub_centers = [
                        ((min_x + max_x + 1) * 0.5, (min_y + bw * 0.5)),
                        ((min_x + max_x + 1) * 0.5, (max_y + 1 - bw * 0.5)),
                    ]
                for scx, scy in sub_centers:
                    candidates.append(
                        RingCandidate(
                            nx=scx / GRID_SIZE,
                            ny=scy / GRID_SIZE,
                            radius_norm=r_norm,
                            score=65,
                            gx=int(scx),
                            gy=int(scy),
                        )
                    )
            continue

        # Deve ter pixels não-vermelhos no miolo (rejeita torres/pontos 100% vermelhos,
        # mas aceita campeões com detalhes vermelhos no rosto como Lee Sin, Zed e Katarina)
        fill_ratio = area / float(bw * bh)
        if fill_ratio < 0.12 or fill_ratio > 0.86:
            continue

        cx_f = (min_x + max_x + 1) * 0.5
        cy_f = (min_y + max_y + 1) * 0.5
        icx = int(cx_f)
        icy = int(cy_f)

        # Mede fração vermelha no miolo interno (50% central da bounding box)
        ix0 = min_x + max(1, bw // 4)
        ix1 = max_x - max(1, bw // 4)
        iy0 = min_y + max(1, bh // 4)
        iy1 = max_y - max(1, bh // 4)
        inner_total = 0
        inner_red = 0
        for ry in range(iy0, iy1 + 1):
            row = ry * w
            for rx in range(ix0, ix1 + 1):
                inner_total += 1
                if raw[row + rx]:
                    inner_red += 1
        inner_red_frac = (inner_red / inner_total) if inner_total > 0 else 1.0
        if inner_red_frac > 0.72:
            continue

        ring_score = int((1.0 - inner_red_frac) * min(100, area * 2))
        radius_norm = ((bw + bh) * 0.25) / GRID_SIZE
        candidates.append(
            RingCandidate(
                nx=cx_f / GRID_SIZE,
                ny=cy_f / GRID_SIZE,
                radius_norm=radius_norm,
                score=ring_score,
                gx=icx,
                gy=icy,
            )
        )

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates[:max_candidates]


class MinimapTracker:
    """Rastreia os 5 campeões inimigos no minimapa com confirmação temporal e alertas Mid."""

    def __init__(
        self,
        similarity_threshold: float = 0.42,
        confirm_frames: int = 2,
        alert_cooldown_s: float = 35.0,
    ) -> None:
        self.similarity_threshold = similarity_threshold
        self.confirm_frames = confirm_frames
        self.alert_cooldown_s = alert_cooldown_s
        self._templates: dict[str, tuple[float, ...]] = {}
        self.reset()

    def reset(self) -> None:
        self._templates.clear()
        self._pending_streaks: dict[str, tuple[int, float, float]] = {}  # champ -> (frames, nx, ny)
        self._static_spot_counts: dict[tuple[int, int], int] = {}  # (gx_bin, gy_bin) -> consecutive frames
        self._last_seen: dict[str, tuple[str, float, float, float]] = {}  # champ -> (zone, nx, ny, game_time_s)
        self._last_alert_time: dict[str, float] = {}
        self._last_alert_zone: dict[str, str] = {}

    def register_enemy_icon(self, champion: str, icon_img: Image.Image) -> bool:
        """Registra o template normalizado de um campeão inimigo da partida atual."""
        vec = extract_portrait_vector(icon_img)
        if vec is None:
            return False
        self._templates[champion] = vec
        return True

    @property
    def registered_champions(self) -> set[str]:
        return set(self._templates.keys())

    def detect_frame(
        self,
        minimap_img: Image.Image,
        alive_enemies: set[str],
        my_team: str = "ORDER",
    ) -> list[MinimapDetection]:
        """Executa detecção invariante à escala de 1 quadro do minimapa."""
        if not self._templates or not alive_enemies:
            return []

        candidates = find_enemy_ring_candidates(minimap_img)
        if not candidates:
            return []

        rgb = minimap_img.convert("RGB")
        mw, mh = rgb.size
        min_dim = min(mw, mh)

        pairs: list[tuple[float, RingCandidate, str]] = []
        active_templates = {c: v for c, v in self._templates.items() if c in alive_enemies}
        if not active_templates:
            return []

        for cand in candidates:
            cx = int(round(cand.nx * mw))
            cy = int(round(cand.ny * mh))
            r_px = cand.radius_norm * min_dim
            # Recorta o interior do retrato usando o raio exato medido no próprio anel
            # (0.60 exclui bordas proporcionalmente mais grossas em escalas pequenas de minimapa 720p)
            crop_radii = tuple(sorted({max(3, int(round(r_px * f))) for f in (0.60, 0.72, 0.82)}))

            best_per_champ: dict[str, float] = {}

            def _eval_center(px_x: int, px_y: int) -> float:
                top_sim = -1.0
                for crop_half in crop_radii:
                    box = (
                        max(0, px_x - crop_half),
                        max(0, px_y - crop_half),
                        min(mw, px_x + crop_half),
                        min(mh, px_y + crop_half),
                    )
                    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
                        continue
                    vec = extract_portrait_vector(rgb.crop(box))
                    if vec is None:
                        continue
                    for champ, tmpl in active_templates.items():
                        sim = cosine_ncc(vec, tmpl)
                        if sim > top_sim:
                            top_sim = sim
                        if sim >= self.similarity_threshold and sim > best_per_champ.get(champ, -1.0):
                            best_per_champ[champ] = sim
                return top_sim

            center_sim = _eval_center(cx, cy)
            # Se a quantização da grade 96x96 deslocou o centro em ~1px (comum em escalas pequenas de HUD 720p),
            # testa micro-ajustes de ±1px ao redor do centro para recuperar alinhamento exato do retrato.
            if center_sim < 0.68:
                step = 1 if r_px <= 10.0 else 2
                for dx, dy in ((-step, 0), (step, 0), (0, -step), (0, step), (-step, -step), (step, step), (-step, step), (step, -step)):
                    if _eval_center(cx + dx, cy + dy) >= 0.82:
                        break
            for champ, best_sim in best_per_champ.items():
                pairs.append((best_sim, cand, champ))

        # Atribuição gulosa 1-para-1 (cada campeão só existe em 1 lugar ao mesmo tempo)
        pairs.sort(key=lambda item: item[0], reverse=True)
        used_champs: set[str] = set()
        used_cands: set[tuple[int, int]] = set()
        detections: list[MinimapDetection] = []

        for sim, cand, champ in pairs:
            ckey = (cand.gx, cand.gy)
            if champ in used_champs or ckey in used_cands:
                continue
            used_champs.add(champ)
            used_cands.add(ckey)
            detections.append(
                MinimapDetection(
                    champion=champ,
                    nx=cand.nx,
                    ny=cand.ny,
                    zone=classify_sr_zone(cand.nx, cand.ny, my_team=my_team),
                    similarity=sim,
                    ring_score=cand.score,
                )
            )
        return detections

    def update(self, minimap_img: Image.Image, snap: GameSnapshot) -> list[MinimapAlert]:
        """Atualiza rastreamento temporal e retorna alertas táticos imediatos para o Mid."""
        alive_enemies = {e.champion for e in snap.enemies if not e.is_dead}
        detections = self.detect_frame(minimap_img, alive_enemies=alive_enemies, my_team=snap.me.team)

        # Rastreia pontos 100% imóveis para suprimir artefatos estáticos do HUD/mapa com baixa similaridade
        active_bins: set[tuple[int, int]] = set()
        filtered_detections: list[MinimapDetection] = []
        for det in detections:
            spot_bin = (int(round(det.nx * GRID_SIZE)), int(round(det.ny * GRID_SIZE)))
            active_bins.add(spot_bin)
            count = self._static_spot_counts.get(spot_bin, 0) + 1
            self._static_spot_counts[spot_bin] = count
            if count >= 25 and det.similarity < 0.68:
                continue
            filtered_detections.append(det)
        for spot_bin in list(self._static_spot_counts.keys()):
            if spot_bin not in active_bins:
                del self._static_spot_counts[spot_bin]

        seen_now = {d.champion: d for d in filtered_detections}
        # Limpa streaks de quem sumiu neste quadro
        for champ in list(self._pending_streaks.keys()):
            if champ not in seen_now:
                del self._pending_streaks[champ]

        alerts: list[MinimapAlert] = []
        now_s = snap.game_time_s
        enemy_jungler = snap.enemy_jungler.champion if snap.enemy_jungler else ""
        enemy_roles = {e.champion: e.position for e in snap.enemies}

        for champ, det in seen_now.items():
            prev = self._pending_streaks.get(champ)
            if prev is not None and math.hypot(det.nx - prev[1], det.ny - prev[2]) <= 0.12:
                streak = prev[0] + 1
            else:
                streak = 1
            self._pending_streaks[champ] = (streak, det.nx, det.ny)

            if streak < self.confirm_frames:
                continue

            self._last_seen[champ] = (det.zone, det.nx, det.ny, now_s)

            # Gera alertas táticos apenas para ameaças relevantes ao Mid (sem spam!)
            role = enemy_roles.get(champ, "")
            is_jg = champ == enemy_jungler or role == "JUNGLE"
            last_t = self._last_alert_time.get(champ, -999.0)
            last_z = self._last_alert_zone.get(champ, "")
            if (now_s - last_t) < self.alert_cooldown_s and last_z == det.zone:
                continue
            if (now_s - last_t) < 14.0:
                continue

            alert = self._build_tactical_alert(champ, role, is_jg, det.zone, now_s)
            if alert is not None:
                self._last_alert_time[champ] = now_s
                self._last_alert_zone[champ] = det.zone
                alerts.append(alert)

        return alerts

    def _build_tactical_alert(
        self,
        champ: str,
        role: str,
        is_jg: bool,
        zone: str,
        now_s: float,
    ) -> MinimapAlert | None:
        if is_jg:
            if zone in {"RIO_SUPERIOR", "SELVA_TOP_ALIADA"}:
                return MinimapAlert(
                    champion=champ,
                    role="JUNGLE",
                    zone=zone,
                    priority="alta",
                    message=f"Atenção: {champ} apareceu no {ZONE_LABELS_PT[zone]}. Joga colado no lado de baixo da lane.",
                    game_time_s=now_s,
                )
            if zone in {"RIO_INFERIOR", "SELVA_BOT_ALIADA"}:
                return MinimapAlert(
                    champion=champ,
                    role="JUNGLE",
                    zone=zone,
                    priority="alta",
                    message=f"Atenção: {champ} apareceu no {ZONE_LABELS_PT[zone]}. Joga colado no lado de cima da lane.",
                    game_time_s=now_s,
                )
            if zone == "TOP_LANE":
                return MinimapAlert(
                    champion=champ,
                    role="JUNGLE",
                    zone=zone,
                    priority="normal",
                    message=f"{champ} apareceu no Top. Mid livre para pressionar.",
                    game_time_s=now_s,
                )
            if zone == "BOT_LANE":
                return MinimapAlert(
                    champion=champ,
                    role="JUNGLE",
                    zone=zone,
                    priority="normal",
                    message=f"{champ} apareceu no Bot. Mid livre para pressionar.",
                    game_time_s=now_s,
                )
            return None

        # Roam de suporte ou side laner entrando nos rios rumo ao Mid
        if role in {"SUP", "TOP", "ADC"} and zone in {"RIO_SUPERIOR", "RIO_INFERIOR"}:
            lado_seguro = "baixo" if zone == "RIO_SUPERIOR" else "cima"
            return MinimapAlert(
                champion=champ,
                role=role,
                zone=zone,
                priority="alta",
                message=f"Cuidado, {champ} subindo pelo {ZONE_LABELS_PT[zone]}. Encosta pro lado de {lado_seguro}.",
                game_time_s=now_s,
            )
        return None

    def format_map_memory(self, now_s: float, max_age_s: float = 90.0) -> str:
        """Resumo das últimas aparições no minimapa para enriquecer os prompts da IA."""
        items: list[str] = []
        for champ, (zone, _nx, _ny, seen_t) in sorted(self._last_seen.items(), key=lambda kv: kv[1][3], reverse=True):
            age = int(max(0.0, now_s - seen_t))
            if age <= max_age_s:
                items.append(f"{champ}: {ZONE_LABELS_PT.get(zone, zone)} (há {age}s)")
        if not items:
            return ""
        return "Minimapa local (últimas aparições): " + " | ".join(items[:5])
