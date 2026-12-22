"""Claude como cérebro do estrategista (opcional e pago). Só liga se JARVIS_CLAUDE_API_KEY estiver no .env.

Usa urllib de propósito: o SDK oficial somaria uns 55 MB de RAM num PC de 4 GB para uma chamada por
minuto e meio. Qualquer falha vira ClaudeError e quem chamou segue com o Gemini.
"""

from __future__ import annotations

import base64
import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
TIMEOUT_S = 60.0
MAX_TOKENS = 8000  # raciocínio + resposta
INPUT_RESERVE_TOKENS = 12_000

# US$ por 1 milhão de tokens (entrada, saída). Modelo desconhecido conta pelo preço mais alto.
PRICES = {"claude-fable": (10.0, 50.0), "claude-opus": (5.0, 25.0), "claude-sonnet": (3.0, 15.0), "claude-haiku": (1.0, 5.0)}
EXACT_PRICES = {
    "claude-opus-5-6": (4.0, 20.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-fable-5-2": (8.0, 40.0),
    "claude-haiku-5-5": (0.1, 0.5),
}
UNKNOWN_PRICE = (10.0, 50.0)

# Erros que não se resolvem sozinhos: insistir a cada 90s só encheria o log.
_FATAL_STATUS = {
    400: "pedido recusado (confira JARVIS_CLAUDE_MODEL, JARVIS_CLAUDE_EFFORT e se há créditos na conta)",
    401: "chave inválida",
    402: "problema de pagamento ou falta de créditos",
    403: "a chave não tem permissão para este modelo",
    404: "modelo não encontrado (confira JARVIS_CLAUDE_MODEL)",
}


class ClaudeError(RuntimeError):
    pass


def price_for(model: str) -> tuple[float, float]:
    if model in EXACT_PRICES:
        return EXACT_PRICES[model]
    return next((price for prefix, price in PRICES.items() if model.startswith(prefix)), UNKNOWN_PRICE)


def cost_usd(model: str, usage: dict[str, Any]) -> float:
    """Custo aproximado, arredondado para cima no cache. O valor oficial é o do Console da Anthropic."""
    price_in, price_out = price_for(model)

    def tokens(name: str) -> int:
        return int(usage.get(name) or 0)

    entry = tokens("input_tokens") + 1.25 * tokens("cache_creation_input_tokens") + 0.1 * tokens("cache_read_input_tokens")
    return (entry * price_in + tokens("output_tokens") * price_out) / 1_000_000


class ClaudeClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        effort: str = "medium",
        max_usd_per_match: float = 1.0,
        on_log: Callable[[str], None] | None = None,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        self._key = api_key.strip()
        self.model = model
        self.effort = effort
        self.max_usd = max_usd_per_match
        self.on_log = on_log or (lambda _msg: None)
        self._open = opener
        self._lock = threading.Lock()
        self.spent_usd = 0.0
        self._off: dict[str, str] = {}  # modelo -> motivo de estar parado nesta partida

    @property
    def configured(self) -> bool:
        return bool(self._key) and "COLE_" not in self._key.upper()

    def new_match(self) -> None:
        with self._lock:
            self.spent_usd = 0.0
            self._off.clear()

    def available(self, model: str = "", max_tokens: int = MAX_TOKENS) -> bool:
        """Há chave, nada quebrado, e o pior caso da próxima análise ainda cabe no limite da partida."""
        model = model or self.model
        if not self.configured:
            return False
        with self._lock:
            if model in self._off:
                return False
            if self.spent_usd + self._worst_case_usd(model, max_tokens) <= self.max_usd:
                return True
            self._off[model] = "limite"
        self.on_log(
            f"Claude ({model}) pausado até a próxima partida: gastou cerca de US$ {self.spent_usd:.2f} "
            f"e o limite é US$ {self.max_usd:.2f}."
        )
        return False

    @staticmethod
    def _worst_case_usd(model: str, max_tokens: int) -> float:
        price_in, price_out = price_for(model)
        return (INPUT_RESERVE_TOKENS * price_in + max_tokens * price_out) / 1_000_000

    def _charge(self, usd: float) -> None:
        with self._lock:
            self.spent_usd += usd

    def ask_json(
        self,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        images: list[bytes],
        model: str = "",
        effort: str = "",
        max_tokens: int = MAX_TOKENS,
        timeout_s: float = TIMEOUT_S,
    ) -> str:
        """Uma pergunta, uma resposta em JSON (texto). Não repete sozinho: o jogo já teria mudado."""
        model = model or self.model
        content: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")},
            }
            for jpeg in images
        ]
        content.append({"type": "text", "text": prompt})
        body = {
            "model": model,
            "max_tokens": max_tokens,
            # O sistema é igual a partida inteira: em cache, só a primeira análise paga o preço cheio dele.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "output_config": {"effort": effort or self.effort, "format": {"type": "json_schema", "schema": schema}},
            "messages": [{"role": "user", "content": content}],
        }
        started = time.monotonic()
        data = self._post(body, timeout_s)
        cost = cost_usd(str(data.get("model") or model), data.get("usage") or {})
        self._charge(cost)
        self.on_log(
            f"Claude ({model}) respondeu em {time.monotonic() - started:.1f}s, cerca de US$ {cost:.4f} "
            f"(partida: US$ {self.spent_usd:.2f} de {self.max_usd:.2f})."
        )
        stop = data.get("stop_reason")
        if stop != "end_turn":
            raise ClaudeError(f"resposta incompleta ({stop})")
        texts = [b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text"]
        if not texts:
            raise ClaudeError("resposta vazia")
        return texts[-1]

    def _post(self, body: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        request = urllib.request.Request(
            API_URL,
            data=json.dumps(body).encode("utf-8"),
            headers={"content-type": "application/json", "x-api-key": self._key, "anthropic-version": API_VERSION},
            method="POST",
        )
        try:
            with self._open(request, timeout=timeout_s) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = self._error_detail(exc)
            reason = _FATAL_STATUS.get(exc.code)
            if reason:
                with self._lock:
                    self._off[body["model"]] = reason
                raise ClaudeError(f"{reason}; desligado até a próxima partida. Detalhe: {detail}") from None
            raise ClaudeError(f"indisponível agora (HTTP {exc.code}). Detalhe: {detail}") from None
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                self._charge(self._worst_case_usd(body["model"], body["max_tokens"]))  # pode ter sido cobrada mesmo sem a resposta chegar
            raise ClaudeError(f"sem conexão ou demorou demais ({type(exc).__name__})") from None
        except ValueError as exc:
            raise ClaudeError(f"chave ou resposta em formato inválido ({type(exc).__name__})") from None
        if not isinstance(data, dict):
            raise ClaudeError("resposta em formato inesperado")
        return data

    @staticmethod
    def _error_detail(exc: urllib.error.HTTPError) -> str:
        try:
            error = json.loads(exc.read()).get("error") or {}
            return f"{error.get('type', '?')}: {str(error.get('message', ''))[:200]}"
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            return "sem detalhe"
