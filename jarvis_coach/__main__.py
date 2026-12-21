"""Interface de linha de comando do LoL Jarvis Coach v2."""

from __future__ import annotations

import argparse
import sys
import time

from . import __version__
from .audio_in import PushToTalkRecorder
from .brain import GeminiBrain
from .coach import JarvisCoach
from .config import load_config
from .live_brain import GeminiLiveSession
from .screen import ScreenCapturer
from .simulator import run_local_benchmark, run_simulation
from .voice import JarvisSpeaker
from .window_focus import enable_windows_dpi_awareness


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="jarvis_coach",
        description="LoL Jarvis Coach v3 — Coach proativo estilo Jarvis + Mid Challenger (~0,4s Live / Helium, 720p leve).",
    )
    parser.add_argument("--version", action="version", version=f"lol-jarvis-coach {__version__}")
    parser.add_argument("--env", default=None, help="Caminho alternativo para o arquivo .env")
    parser.add_argument("--mode", choices=["live", "helium"], default=None, help="Sobrescreve COACH_MODE do .env")
    parser.add_argument("--test-voice", action="store_true", help="Testa a voz PT-BR em RAM (edge-tts/SAPI)")
    parser.add_argument("--test-live", action="store_true", help="Testa conexão e latência em ms do Gemini Live 1")
    parser.add_argument(
        "--test-capture",
        action="store_true",
        help="Tira um print 720p de teste e salva debug_lane.jpg + debug_minimap.jpg",
    )
    parser.add_argument(
        "--test-mic",
        action="store_true",
        help="Grava 4 segundos do microfone e testa pergunta e resposta por voz",
    )
    parser.add_argument("--benchmark", action="store_true", help="Mede uso de CPU/ms local (sem precisar de API)")
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Simula uma partida Mid (Ahri vs Yasuo) usando sua chave da API sem precisar abrir o LoL",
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

    if args.test_voice:
        print(f"Testando voz '{config.voice_name}' (ritmo {config.voice_rate}, áudio 100% em RAM)...")
        speaker = JarvisSpeaker(config)
        try:
            speaker.speak(
                "Jarvis online. Dragão em cinquenta segundos, empurra a wave do mid agora e garante prioridade."
            )
            speaker.wait_idle(timeout_s=15.0)
            print("Teste de voz concluído.")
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
                "Diga em 1 frase curta em português do Brasil: Jarvis conectado no modo instantâneo, pronto para o Mid."
            )
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline and (not done or session.is_speaking):
                time.sleep(0.1)
            print("Teste Live concluído.")
            return 0
        finally:
            session.close()

    if args.test_capture:
        enable_windows_dpi_awareness()
        cap = ScreenCapturer(
            monitor_index=config.monitor_index,
            minimap_side=config.minimap_side,
            minimap_ratio=config.minimap_ratio,
            lane_max_width=config.lane_max_width,
        )
        try:
            saved = cap.save_debug_images(config.base_dir)
        finally:
            cap.close()
        if saved is None:
            print("[ERRO] Não foi possível capturar a tela. Verifique se 'mss' e 'Pillow' estão instalados.")
            return 1
        lane_path, minimap_path = saved
        print(f"Captura 720p salva com sucesso!\n- Lane: {lane_path}\n- Minimapa: {minimap_path}")
        print("Abra debug_minimap.jpg com o LoL em Sem Moldura para conferir se o minimapa ficou certinho.")
        return 0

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
            print(f"Jarvis: {reply}")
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
