"""Interface de linha de comando do LoL Jarvis Coach v4.7."""

from __future__ import annotations

import argparse
import sys
import time

from . import __version__
from .audio_in import PushToTalkRecorder
from .brain import FAST_TOKENS, GLANCE_SCHEMA, GeminiBrain
from .claude_api import ClaudeError
from .coach import JarvisCoach
from .config import Config, load_config
from .ddragon import DataDragonClient
from .live_brain import GeminiLiveSession
from .minimap_calibration import MIN_CALIBRATION_SCORE, MinimapCalibrator
from .screen import ScreenCapturer
from .simulator import run_local_benchmark, run_simulation
from .voice import CURATED_JARVIS_VOICES, JarvisSpeaker, list_gemini_ptbr_voices
from .window_focus import enable_windows_dpi_awareness, get_lol_window_rect


def _test_capture(config: Config) -> int:
    """Confere se o Jarvis enxerga o jogo no modo de tela atual e quanto isso custa."""
    enable_windows_dpi_awareness()
    cap = ScreenCapturer(
        monitor_index=config.monitor_index,
        minimap_side=config.minimap_side,
        minimap_ratio=config.minimap_ratio,
        lane_max_width=config.lane_max_width,
        backend=config.capture_backend,
    )
    try:
        if get_lol_window_rect() is not None:
            print("LoL aberto! Volte para o jogo AGORA (Alt+Tab). Tiro as fotos em 8 segundos...")
            time.sleep(8.0)
        for line in cap.describe_capture_target():
            print(line)
        # Em tela preta, a troca de método leva algumas tentativas (igual durante a partida)
        for _ in range(5):
            if cap.capture_minimap_image() is not None:
                break
            time.sleep(0.5)
        problem = cap.last_problem
        saved = cap.save_debug_images(config.base_dir)
        if saved is None:
            print(f"[ERRO] A tela não foi capturada: {cap.last_problem or problem or 'sem imagem'}")
            print("Se o LoL está em Tela Cheia, troque para Sem Moldura (Vídeo -> Modo de Janela).")
            return 1
        times = []
        for _ in range(10):
            t0 = time.perf_counter()
            cap.capture_minimap_image()
            times.append((time.perf_counter() - t0) * 1000.0)
            time.sleep(0.05)
        method = "Tela Cheia (DXGI)" if cap.active_backend == "dxgi" else "Janela/Sem Moldura (GDI)"
        print(f"Captura OK! Método: {method} | foto do minimapa: {sorted(times)[5]:.1f} ms")

        map_image = DataDragonClient(cache_dir=config.ddragon_cache_dir).get_map_image()
        if map_image is not None:
            calibrator = MinimapCalibrator(map_image)
            corners = ((side, cap.capture_corner(side)) for side in ("right", "left"))
            found = [f for side, img in corners if img is not None and (f := calibrator.locate(img, side))]
            score, box = max(found, key=lambda f: f[0]) if found else (0.0, None)
            if box is not None and score >= MIN_CALIBRATION_SCORE:
                cap.set_minimap_box(box)
                saved = cap.save_debug_images(config.base_dir) or saved
                side_pt = "direito" if box.side == "right" else "esquerdo"
                print(f"Minimapa encontrado: {box.ratio:.3f} da altura, lado {side_pt} (certeza {score:.2f}).")
            else:
                print(f"Minimapa não reconhecido (certeza {score:.2f}). Normal se nenhuma partida está aberta.")
        print(f"Confira as imagens:\n- Tela: {saved[0]}\n- Minimapa: {saved[1]}")
        return 0
    finally:
        cap.close()


def _test_claude(config: Config) -> int:
    """Uma análise de verdade sobre a partida simulada: valida a chave e mostra a qualidade e o custo."""
    from .simulator import sample_context

    brain = GeminiBrain(config)
    if not brain.claude.configured:
        print("[ERRO] Cole sua chave em JARVIS_CLAUDE_API_KEY no .env antes de rodar --test-claude.")
        return 1
    if not brain.claude.available():
        print("[ERRO] JARVIS_CLAUDE_MAX_USD_PER_MATCH está baixo demais para uma única análise deste modelo.")
        return 1
    print(f"Pedindo uma análise ao Claude ({config.claude_model}, esforço {config.claude_effort})...")
    plan = brain.strategic_plan(sample_context(), only_claude=True)
    if plan is None:
        print("[ERRO] O Claude não respondeu direito; o motivo está acima. Em jogo, o Gemini assumiria.")
        return 1
    print(f"Leitura: {plan.reading}\nPlano: {plan.plan}")
    for call in plan.calls:
        print(f"- [{call.when}] {call.text}")
    # O modelo rápido olha a tela antes de cada call: precisa responder em poucos segundos.
    quick = ""
    try:
        quick = brain.claude.ask_json(
            "Responda só o JSON pedido.",
            "A partida está em 5 contra 5 e ninguém está na base. A frase 'Barão agora' faz sentido?",
            GLANCE_SCHEMA,
            [],
            model=config.claude_fast_model,
            effort="low",
            max_tokens=FAST_TOKENS,
        )
    except ClaudeError as exc:
        print(f"[CLAUDE] {exc}")
    if not quick:
        print(f"[AVISO] O modelo rápido ({config.claude_fast_model}) não respondeu; as calls sairão sem conferir a tela.")
    print("Claude funcionando: ele será usado no estrategista da próxima partida.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="jarvis_coach",
        description="LoL Jarvis Coach v4.7 — Coach proativo estilo Jarvis + Mid Challenger (~0,4s Live / Helium, 720p leve).",
    )
    parser.add_argument("--version", action="version", version=f"lol-jarvis-coach {__version__}")
    parser.add_argument("--env", default=None, help="Caminho alternativo para o arquivo .env")
    parser.add_argument("--mode", choices=["live", "helium"], default=None, help="Sobrescreve COACH_MODE do .env")
    parser.add_argument(
        "--list-voices",
        action="store_true",
        help="Lista as melhores vozes estilo Jarvis + vozes nativas pt-BR do Google (Live e Gemini 3.8 TTS)",
    )
    parser.add_argument(
        "--test-voice",
        action="store_true",
        help="Testa a voz PT-BR com jargões do LoL (Gemini 3.8 TTS -> Edge TTS -> SAPI)",
    )
    parser.add_argument("--test-live", action="store_true", help="Testa conexão e latência em ms do Gemini Live 1")
    parser.add_argument(
        "--test-capture",
        action="store_true",
        help="Testa a captura (inclusive em Tela Cheia), mede ms por foto e acha o tamanho do minimapa",
    )
    parser.add_argument(
        "--test-mic",
        action="store_true",
        help="Grava 4 segundos do microfone e testa pergunta e resposta por voz",
    )
    parser.add_argument(
        "--test-claude",
        action="store_true",
        help="Testa a chave do Claude com uma análise do estrategista (gasta alguns centavos de crédito)",
    )
    parser.add_argument("--benchmark", action="store_true", help="Mede uso de CPU/ms local (sem precisar de API)")
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Simula uma partida Mid (Mono Irelia vs Yasuo) usando sua chave da API sem precisar abrir o LoL",
    )
    parser.add_argument("--no-audio", action="store_true", help="Na simulação, apenas imprime sem tocar áudio")

    args = parser.parse_args(argv)
    config = load_config(args.env)
    if args.mode:
        from dataclasses import replace

        config = replace(config, coach_mode=args.mode)

    if args.benchmark:
        run_local_benchmark()
        return 0

    if args.list_voices:
        print("=== VOZES RECOMENDADAS ESTILO JARVIS (funcionam no Gemini Live 1 e no Gemini 3.8 TTS) ===")
        for name, desc in CURATED_JARVIS_VOICES:
            marker = "  <-- ATUAL" if name.lower() == config.live_voice_name.lower() else ""
            print(f"  - {name:<10} : {desc}{marker}")
        print("\nPara trocar, edite LIVE_VOICE_NAME=<nome_ou_id> no arquivo .env.")
        if config.has_valid_api_key:
            print("\nConsultando biblioteca estendida de vozes nativas pt-BR do Google...")
            voices, err = list_gemini_ptbr_voices(config.gemini_api_key, page_size=50)
            if err:
                print(f"  [AVISO] Não foi possível listar vozes estendidas agora: {err}")
            elif voices:
                print(f"  Encontradas {len(voices)} vozes nativas pt-BR (mostrando até 25):")
                for v in voices[:25]:
                    extra = " | ".join(p for p in (v["gender"], v["description"]) if p)
                    print(f"  - {v['id']:<28} {extra}")
                print("  Dica: qualquer ID acima pode ser colado em LIVE_VOICE_NAME no .env!")
        else:
            print("\n[DICA] Configure GEMINI_API_KEY no .env para listar também as 107 vozes nativas pt-BR do Google.")
        return 0

    if args.test_voice:
        print(
            f"Testando voz PT-BR com jargões de LoL "
            f"(motor={config.tts_engine}, voz Gemini={config.live_voice_name}, fallback Edge={config.voice_name})..."
        )
        speaker = JarvisSpeaker(config)
        try:
            speaker.speak(
                f"{config.main_champion}, empilha quatro stacks, faz slow push na wave de canhão "
                "e volta base pro Cetro Vampírico antes do gank e do spike de BORK."
            )
            speaker.wait_idle(timeout_s=18.0)
            engine_tag = speaker.last_engine_used or "desconhecido"
            print(f"Teste de voz concluído (motor usado: {engine_tag}).")
        finally:
            speaker.close()
        return 0

    if args.test_live:
        if not config.has_valid_api_key:
            print("[ERRO] Configure GEMINI_API_KEY no .env antes de rodar --test-live.")
            return 1
        print(f"Testando Gemini Live ({config.live_model}, voz {config.live_voice_name})...")
        done = False

        def _on_tr(txt: str) -> None:
            nonlocal done
            print(f"Jarvis Live: {txt}")
            done = True

        session = GeminiLiveSession(
            config=config,
            on_transcript=_on_tr,
            on_status=lambda m: print(f"[LIVE] {m}"),
        )
        try:
            if not session.start(connect_timeout_s=8.0):
                print(f"[AVISO] Live indisponível ({session.fatal_error}). O Jarvis usará o modo Helium automaticamente.")
                return 1
            session.prompt_speech(
                f"Diga em 1 frase curta em português do Brasil natural com jargões de LoL: "
                f"Jarvis conectado. {config.main_champion}, empilha quatro stacks e prepara o slow push "
                f"da wave de canhão antes do gank."
            )
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline and (not done or session.is_speaking):
                time.sleep(0.1)
            print("Teste Live concluído.")
            return 0
        finally:
            session.close()

    if args.test_capture:
        return _test_capture(config)

    if args.test_claude:
        return _test_claude(config)

    if args.test_mic:
        if not config.has_valid_api_key:
            print("[ERRO] Configure GEMINI_API_KEY no .env antes de rodar --test-mic.")
            return 1
        print("Gravando 4 segundos do seu microfone... Faça uma pergunta sobre LoL agora!")
        rec = PushToTalkRecorder()
        wav = rec.record_fixed(duration_s=4.0)
        if not wav:
            print("[ERRO] Não foi possível gravar áudio. Verifique seu microfone padrão no Windows.")
            return 1
        print(f"Áudio capturado ({len(wav) // 1024} KB). Consultando {config.gemini_model} em streaming...")
        brain = GeminiBrain(config)
        speaker = JarvisSpeaker(config)
        try:
            reply = brain.answer_voice_question(
                audio_wav=wav,
                snapshot=None,
                capture=None,
                on_sentence=lambda s: speaker.speak(s, interrupt=False),
            )
            print(f"Jarvis ({brain.active_model}): {reply}")
            speaker.wait_idle(timeout_s=15.0)
        finally:
            speaker.close()
        return 0

    if args.simulate:
        run_simulation(config, speak=not args.no_audio)
        return 0

    coach = JarvisCoach(config)
    coach.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
