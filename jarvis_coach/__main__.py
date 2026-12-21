"""Interface de linha de comando do LoL Jarvis Coach."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .audio_in import PushToTalkRecorder
from .brain import GeminiBrain
from .coach import JarvisCoach
from .config import load_config
from .screen import ScreenCapturer
from .simulator import run_simulation
from .voice import JarvisSpeaker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="jarvis_coach",
        description="LoL Jarvis Coach — Coach proativo de IA por voz (foco Mid, ultraleve para PCs sem GPU).",
    )
    parser.add_argument("--version", action="version", version=f"lol-jarvis-coach {__version__}")
    parser.add_argument("--env", default=None, help="Caminho alternativo para o arquivo .env")
    parser.add_argument("--test-voice", action="store_true", help="Testa a voz PT-BR do Jarvis no seu fone")
    parser.add_argument(
        "--test-capture",
        action="store_true",
        help="Tira um print de teste e salva debug_lane.jpg + debug_minimap.jpg para conferir o recorte 720p",
    )
    parser.add_argument(
        "--test-mic",
        action="store_true",
        help="Grava 4 segundos do microfone e envia ao Gemini Helium para testar pergunta e resposta por voz",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Simula uma partida Mid (Ahri vs Yasuo) usando sua chave da API sem precisar abrir o LoL",
    )
    parser.add_argument("--no-audio", action="store_true", help="Na simulação, apenas imprime sem tocar áudio")

    args = parser.parse_args(argv)
    config = load_config(args.env)

    if args.test_voice:
        print(f"Testando voz '{config.voice_name}' (ritmo {config.voice_rate})...")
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

    if args.test_capture:
        cap = ScreenCapturer(
            monitor_index=config.monitor_index,
            minimap_side=config.minimap_side,
            minimap_ratio=config.minimap_ratio,
        )
        saved = cap.save_debug_images(config.base_dir)
        if saved is None:
            print("[ERRO] Não foi possível capturar a tela. Verifique se 'mss' e 'Pillow' estão instalados.")
            return 1
        lane_path, minimap_path = saved
        print(f"Captura salva com sucesso!\n- Lane: {lane_path}\n- Minimapa: {minimap_path}")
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
        print(f"Áudio capturado ({len(wav) // 1024} KB). Consultando {config.gemini_model}...")
        brain = GeminiBrain(config)
        reply = brain.answer_voice_question(audio_wav=wav, snapshot=None, capture=None)
        print(f"Jarvis: {reply}")
        speaker = JarvisSpeaker(config)
        try:
            speaker.speak(reply)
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
