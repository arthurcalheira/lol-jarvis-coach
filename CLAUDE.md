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
- **Weak PC, no GPU, 4 GB of RAM.** RAM is the bottleneck, so avoid holding images or loading modules that are not needed. Stay under about 1% of one core. No NumPy, OpenCV, PyTorch or local speech models (the only exception is NumPy pulled in by `dxcam`, imported only in exclusive full screen); image work uses Pillow's C operations and audio uses `array`. Run `--benchmark` (CPU and RAM) after touching `minimap_tracker`, `screen`, `audio_in`, `live_api` or `mid_knowledge`.
- **Free Tier.** API calls are rationed by the anti-spam gaps, model cooldowns and motion check described below.

## Architecture

`JarvisCoach` (`coach.py`) owns every component and runs the main loop, polling every `POLL_INTERVAL_S`: Champ Select (`lcu.py`) → live match (`live_api.py` produces an immutable `GameSnapshot`) → post-game report in `logs/partidas/`.

### Two brains, two voices

- **Live** (default): `live_brain.GeminiLiveSession` is a WebSocket session with native audio, running on its own asyncio thread. Other threads only reach it through `_enqueue`. It can call the four local tools registered in `coach._build_live_tool_handlers`; their names must match `build_live_tool_declarations` and the names in the system prompt.
- **Helium**: `brain.GeminiBrain` makes REST calls, and `voice.JarvisSpeaker` speaks the result (Gemini TTS → Edge TTS → Windows SAPI).

Live mode still uses `GeminiBrain` for periodic `WAVE_CHECK` triage, hands-free questions when the wake word is required, the pre-game brief and the post-game report. If Live never connects or dies mid-match, `_using_live_voice` becomes false and everything moves to Helium. Use `coach._say_direct` to speak fixed text in whichever voice is active. Features usually need handling in both paths, and the two system prompts (`brain.py`, `live_brain.py`) duplicate the pool and pronunciation rules, so edit them together. Timers and game-phase rules live once in `prompts.GAME_PLAN_RULES`; the per-call state block is `prompts.build_match_context`, which always opens with `facts.situation`.

### Match memory

`match_memory.MatchMemory` is the deterministic record of the match (deaths, fights, objectives, items, jungler sightings, dialogue). It is rebuilt from the cumulative Live Client events, so a restart mid-match recovers it. Both brains get `render()`. A Live session that connects without a resumption handle is reseeded through `context_provider`, and the 60 s telemetry sync sends only `drain_updates()`. Everything Jarvis says goes through `coach._record_jarvis_line` exactly once: from the Live transcript in Live mode, at speak time in Helium.

### Facts, ready-made calls and the strategist

- `facts.py` holds what must never be wrong: who is dead and which towers stand. `contradiction(text, snap)` rejects AI text that conflicts with it. `siege(snap, seen)` says whether the player's base or Nexus is under attack, and overrides every other subject. `crowded(text, snap, seen)` rejects a line that sends the player where enemies were just seen. Live audio cannot be filtered before it is heard, so there it only logs `ERRO DE FATO`.
- The player does not always play Mid (`facts.my_lane`, `snap.me.position`), and the game client may be in English: `ItemInfo.name` is what the client shows, `name_pt` the Portuguese name, and `ddragon.learn_client_language` switches the names Jarvis says. The API stops listing the ADC's boots mid-game (`facts.boots_are_hidden`).
- `calls.py` builds spoken lines from exact numbers, with no AI. A `CoachTrigger` with `line` set is spoken verbatim; only `MATCH_START`, `WAVE_CHECK` and `MANUAL_INSPECT` still ask a model. Return `""` when there is nothing specific to say. After changing a line, print it in several game states and read it: tests do not catch bad coaching.
- Every ready line passes `TriggerEngine._pointless` (repeated, impossible, crowded, or contradicting the goal of the previous call). Macro kinds in `coach.GLANCE_TRIGGERS` also go through `brain.glance`: with a Claude key and an enemy near the player on the minimap, the fast model says whether the player is fighting or already doing it, and only those two answers veto the line. Do not let it judge the whole sentence: when it could, it blocked 23 of 23 calls in a real match, mostly wrongly. If the glance itself fails, the line is spoken.
- `build_plan.BuildPlan` holds the ONE item the player is building. The player's own words (`hear_player`) beat the strategist (`propose`), a started item is never swapped, and all gold maths comes from the recipe. Any line that names an item must take it from there (`calls._spend`). `habits.py` gives farm and vision tips, rate-limited; `MinimapTracker.fight` finds teamfights from clusters on the minimap.
- While the player is dead Jarvis says only the purchase (`calls.shop_while_dead`), once and in a few words: the player asked him to stop reporting deaths. With `DEATH_CALLS=true`, only a `STRATEGY` line analysed after that death may be spoken; there are no canned death lines. Summoner spell cooldowns are not in any API, so no line may count on Teleport.
- `strategist.py` is a slow, high-thinking model running on its own thread (`coach._think_macro`), never holding `_busy_lock`. It returns calls tied to a condition from `CONDITIONS`; `Strategist.ready_call` checks the condition on every snapshot, and the whole plan is discarded when a tower, base structure or epic objective falls. Deaths and those events also trigger a new analysis. A new condition needs an entry in `CONDITIONS` and in `_holds`. `team_read.py` computes the team-behaviour text it reads.
- `claude_api.py` is the optional paid strategist, on only when `JARVIS_CLAUDE_API_KEY` is set. It calls the Messages API with `urllib` on purpose: the official SDK adds about 55 MB of RAM. It never retries, stops at the per-match dollar cap (worst case reserved up front), and any `ClaudeError` falls back to Gemini in the same turn. Keep the `JARVIS_` prefix: other tools set `ANTHROPIC_API_KEY` and `CLAUDE_*`.
- `macro_guide.py` holds the macro knowledge as "if X, do Y" rules. `render(snap)` returns only the part that applies now (phase, gold lead, numbers, open base, champion role) and goes into every context through `build_match_context`; `PRINCIPLES` is static and lives in the strategist system prompt, which is cached. Do not send the whole guide: mixing phases is what produced early-game advice in late game.
- `match_log.py` writes `logs/partidas/*_log.txt` (everything from `coach._log`, plus file-only `DECISÃO`, `ESTADO`, `EVENTO` and `PLANO` lines). Ask the user for this file when they report a bad call.

### Proactive flow

`TriggerEngine.evaluate(snapshot)` is deterministic and returns at most one `CoachTrigger`; the order of its checks is the priority order. `coach._run_proactive_trigger` then speaks `trigger.line`, or captures the screen if needed and asks a brain. Call `evaluate` on every snapshot, passing `can_speak=False` when muted or busy, so its state never goes stale. Things to know when adding a trigger:

- `mark_spoken` drives the anti-spam gap and must be called only when Jarvis actually speaks.
- Lane triggers must be gated on `snap.phase == "early_lane"`. `triggers.CombatMonitor` suppresses calls during fights; the exceptions are listed at the top of `TriggerEngine._choose`.
- One-shot flags belong in `TriggerEngine._ONE_SHOTS`, so `release(trigger)` can re-arm a call that was dropped before being spoken.
- `coach._still_worth_saying` re-checks combat, death, mute and player requests right before speaking, because capture and inference take seconds.
- `WAVE_CHECK` (`brain.PERIODIC_TRIGGERS`) goes through the REST brain's JSON "speak or stay silent" decision first even in Live mode, because the Live model would otherwise say its silence out loud.
- Wave decisions use two frames about 1.2s apart (`capture_wave_pair`) so the model can see which way minions move. The trigger kinds that get this are listed in `coach._capture_for_trigger`.
- `_busy_lock` serializes analyses: proactive work is dropped if the lock is held, recorded voice questions wait for it. The code that starts a worker thread acquires the lock and the worker releases it in `finally`.

`MinimapTracker` runs on its own thread (2 FPS in `early_lane`, 1 FPS after) and skips `_busy_lock`. "Vindo pro Mid" requires the distance to Mid to fall over several frames; "Mid livre" requires the lane opponent to be dead. `coach._can_minimap_alert` applies the anti-spam gap to `normal` alerts; `alta` may interrupt anything except an answer the player asked for. `minimap_calibration` finds the real minimap size by matching the official map image; it must wait for the game clock (`CALIBRATE_FROM_S`), because the Live Client API already answers on the loading screen, where there is no minimap. `find_enemy_rings` and `find_ally_rings` look for circles of the fixed size `ICON_RADIUS` in the exact border colour; do not learn the size during the match (a tower read as a champion once taught it wrong and blinded the tracker for 30 minutes). `split_camera` erases the white camera rectangle, which otherwise breaks portrait matching, and its centre identifies the player when another icon covers theirs. Check changes against real minimap crops, not only the synthetic ones in the tests. `MinimapTracker.view` says where the player is and which enemies are near, and two or more near counts as a fight (`coach._in_the_crowd`). An ally missing from the view may just be unrecognised.

### Tactical knowledge

`mid_knowledge.py` builds the "INTELIGÊNCIA TÁTICA MID" block injected into both brains, combining hand-written profiles and playbooks with current-patch data from `ddragon.py` (cached in `cache/ddragon`). Season 2026 objective timers are constants in `triggers.py` and are also written as text in `prompts.GAME_PLAN_RULES`; the wave clock is in `analyze_wave_clock`.

## Behaviours that are easy to break

- **Live session input:** never call `send_client_content` while microphone audio is streaming. During push-to-talk, send only frames, via `send_realtime_frame`. `sync_idle_context` is for idle moments only.
- **Live model differences:** `thinking_level`, Google Search and the custom vocabulary are sent only to `live-1` and `4-live`; `gemini-3.8-live` rejects `thinking_level` with error 1007.
- **Live error handling** in `_session_supervisor` depends on order. A 1008 "inactivity" close means standby on the same model, not a failure. Error 1007 drops vocabulary, then search, then tools before changing model. The model is only downgraded if the session has never connected.
- **REST failover** (`GeminiBrain`): 429/5xx/404 or a timeout puts a model on cooldown (doubling on repeated failures) and tries the next one. Every call has a timeout, never below 10 s (Google rejects shorter deadlines with a 400). Not every model accepts `MINIMAL` thinking: go through `thinking_level_for`. When streaming, there is no failover once a sentence has been emitted, or the player would hear two answers.
- **Screen capture:** everything runs on one capture thread inside `ScreenCapturer`. Never create `mss` objects per thread: each keeps a full frame in RAM. GDI returns black in exclusive full screen, so `auto` switches to `dxgi_capture`.
- **Live turn state:** `is_busy` covers "waiting for the reply" as well as "speaking". Sending text while it is true cancels the reply. `interrupt()` also discards the rest of the turn the server is still streaming.
- **Speech worker:** `JarvisSpeaker.is_speaking` counts queued jobs, so every path must reach `task_done()` or Jarvis stays "busy" forever.
- **Hotkeys:** push-to-talk press and release run in order on one queue; the other hotkeys each spawn a thread.

## Configuration and releases

- A new setting needs three edits: the frozen `Config` dataclass, `load_config()` (which repeats the default), and `.env.example`. Existing users keep their old `.env`, so the default has to work without the new key, and a changed default does not reach them unless `load_config()` also clamps the old value. Real environment variables override `.env`, which is read from the current directory.
- `atualizar.bat` pulls `main` straight to users' machines, so anything merged to `main` is a release. It overwrites files but never deletes ones removed from the repo. A new runtime-generated top-level path must be added to `$ProtectedTopLevel` in `scripts/atualizar.ps1` and to `.gitignore`.
- The updater shows `__version__` from `jarvis_coach/__init__.py` (`0.4.7` = "v4.7"). Banner text in `coach.py`, `__main__.py`, the `.bat` files, `README.md` and `.env.example` is hardcoded separately.
