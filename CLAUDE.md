# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Windows 11 voice coach for League of Legends (Mid lane, Irelia/Akali/Ahri pool). It reads Riot's local APIs and the screen, and talks to the player in Brazilian Portuguese through Gemini. All AI runs in the cloud. Code comments, docstrings, logs, prompts and commit messages are in PT-BR; keep them that way.

## Commands

```bash
python -m unittest discover -s tests                 # full suite
python -m unittest tests.test_triggers               # one module
python -m unittest tests.test_triggers.TestObjectivesAndTriggers.test_season_2026_objective_timers

python -m jarvis_coach --benchmark                   # local CPU/ms cost; no API key needed, runs on Linux
python -m jarvis_coach --simulate --no-audio         # trigger + REST brain over a fake match; needs GEMINI_API_KEY
python -m jarvis_coach [--mode live|helium]          # the real app
```

There is no linter, build step or CI. The tests need only Pillow: `google-genai`, `mss`, `sounddevice`, `edge-tts` and `miniaudio` can all be missing, because they are imported lazily inside functions and the tests stub `google.genai.types` in `sys.modules`. Keep new uses of those packages lazy, and inject fakes through the existing `client=` / `pcm_player=` constructor parameters.

On Windows, users run the `.bat` files (`instalar`, `iniciar_jarvis`, `testar_jarvis`, `atualizar`) against `.venv\Scripts\python.exe`. Hotkeys, LoL window detection and SAPI speech are Win32-only. Elsewhere they are no-ops, and `is_lol_window_focused()` returns `True`, so those paths cannot be verified on Linux.

## Hard constraints

- **Riot/Vanguard fair play.** Passive reads only: Live Client Data API (`127.0.0.1:2999`), the LCU `lockfile`, screen capture, and `GetAsyncKeyState` polling. Never read game memory, inject anything, send input, install keyboard/mouse hooks, guess what is in fog of war, or track enemy ultimate cooldowns. The prompts state the last two rules as well.
- **Weak PC, no GPU.** Stay under about 1% of one core. No NumPy, OpenCV, PyTorch or local speech models; image work uses Pillow's C operations and audio uses `array`. Run `--benchmark` after touching `minimap_tracker`, `screen`, `audio_in`, `live_api` or `mid_knowledge`.
- **Free Tier.** API calls are rationed by the anti-spam gaps, model cooldowns and motion check described below.

## Architecture

`JarvisCoach` (`coach.py`) owns every component and runs the main loop, polling every `POLL_INTERVAL_S`: Champ Select (`lcu.py`) → live match (`live_api.py` produces an immutable `GameSnapshot`) → post-game report in `logs/partidas/`.

### Two brains, two voices

- **Live** (default): `live_brain.GeminiLiveSession` is a WebSocket session with native audio, running on its own asyncio thread. Other threads only reach it through `_enqueue`. It can call the three local tools registered in `coach._build_live_tool_handlers`; their names must match `build_live_tool_declarations` and the names in the system prompt.
- **Helium**: `brain.GeminiBrain` makes REST calls, and `voice.JarvisSpeaker` speaks the result (Gemini TTS → Edge TTS → Windows SAPI).

Live mode still uses `GeminiBrain` for periodic `WAVE_CHECK` triage, hands-free questions when the wake word is required, the pre-game brief and the post-game report. If Live never connects or dies mid-match, `_using_live_voice` becomes false and everything moves to Helium. Use `coach._say_direct` to speak fixed text in whichever voice is active. Features usually need handling in both paths, and the two system prompts (`brain.py`, `live_brain.py`) duplicate the pool, timers and rules, so edit them together.

### Proactive flow

`TriggerEngine.evaluate(snapshot)` is deterministic and returns at most one `CoachTrigger`; the order of its checks is the priority order. `coach._run_proactive_trigger` then captures the screen if the trigger needs vision, and asks a brain. Things to know when adding a trigger:

- `mark_spoken` drives the anti-spam gap and must be called only when Jarvis actually speaks.
- `WAVE_CHECK` goes through the REST brain's JSON "speak or stay silent" decision first even in Live mode, because the Live model would otherwise say its silence out loud.
- Wave decisions use two frames about 2.2s apart (`capture_wave_pair`) so the model can see which way minions move. The trigger kinds that get this are listed in `coach._capture_for_trigger`.
- `_busy_lock` serializes analyses: proactive work is dropped if the lock is held, recorded voice questions wait for it. The code that starts a worker thread acquires the lock and the worker releases it in `finally`.

`MinimapTracker` runs separately on its own 2 FPS thread. Its alerts skip both the trigger engine and `_busy_lock` and are spoken immediately.

### Tactical knowledge

`mid_knowledge.py` builds the "INTELIGÊNCIA TÁTICA MID" block injected into both brains, combining hand-written profiles and playbooks with current-patch data from `ddragon.py` (cached in `cache/ddragon`). Season 2026 objective timers are constants in `triggers.py` and are also written as text in both system prompts; the wave clock is in `analyze_wave_clock`.

## Behaviours that are easy to break

- **Live session input:** never call `send_client_content` while microphone audio is streaming. During push-to-talk, send only frames, via `send_realtime_frame`. `sync_idle_context` is for idle moments only.
- **Live model differences:** `thinking_level`, Google Search and the custom vocabulary are sent only to `live-1` and `4-live`; `gemini-3.8-live` rejects `thinking_level` with error 1007.
- **Live error handling** in `_session_supervisor` depends on order. A 1008 "inactivity" close means standby on the same model, not a failure. Error 1007 drops vocabulary, then search, then tools before changing model. The model is only downgraded if the session has never connected.
- **REST failover** (`GeminiBrain`): 429/5xx/404 puts a model on cooldown and tries the next one. When streaming, there is no failover once a sentence has been emitted, or the player would hear two answers.
- **Screen capture:** `mss` handles are per-thread (`threading.local`); don't share one across threads.
- **Hotkeys:** push-to-talk press and release run in order on one queue; the other hotkeys each spawn a thread.

## Configuration and releases

- A new setting needs three edits: the frozen `Config` dataclass, `load_config()` (which repeats the default), and `.env.example`. Existing users keep their old `.env`, so the default has to work without the new key. Real environment variables override `.env`, which is read from the current directory.
- `atualizar.bat` pulls `main` straight to users' machines, so anything merged to `main` is a release. It overwrites files but never deletes ones removed from the repo. A new runtime-generated top-level path must be added to `$ProtectedTopLevel` in `scripts/atualizar.ps1` and to `.gitignore`.
- The updater shows `__version__` from `jarvis_coach/__init__.py` (`0.3.2` = "v3.2"). Banner text in `coach.py`, `__main__.py`, the `.bat` files, `README.md` and `.env.example` is hardcoded separately.
