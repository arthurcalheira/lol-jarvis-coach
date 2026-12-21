# LoL Jarvis Coach

Coach proativo de IA por voz em português (estilo **Jarvis**) para **League of Legends**, focado em **Mid lane** e projetado do zero para **PCs fracos no Windows 11 (sem placa de vídeo dedicada, 720p)** — **0% de IA pesada rodando na sua máquina**.

## Como funciona (leve pro FPS e seguro pro Vanguard)

- **Dados exatos (0,1% CPU):** lê a **Riot Live Client Data API** oficial (`https://127.0.0.1:2999/liveclientdata/allgamedata`) a cada 1,5s — ouro, nível, vida, mana, CS, KDA, itens dos 10 campeões e eventos (Season 2026: Dragão/Ancião, Larvas às 08:00, Arauto às 15:00, Barão às 20:00).
- **Visão leve da wave e do minimapa (<1% CPU):** em vez de gravar vídeo contínuo, tira **1 print 480p leve + 1 recorte ampliado do minimapa** só nos check-ins (a cada ~35s na fase de rotas), em gatilhos importantes (ouro alto, objetivo em 60s, vida baixa) ou quando você aperta o botão.
- **Cérebro na nuvem (`gemini-helium`):** analisa o estado da partida + a imagem da wave + o minimapa com `thinking_level=MINIMAL` (~1s de resposta) e **fica em silêncio** quando não há nada novo ou útil para dizer (anti-spam).
- **Voz bidirecional (0% CPU de IA local):**
  - **Jarvis falando:** `edge-tts` (`pt-BR-AntonioNeural`) tocado via `winmm.dll` nativo do Windows (com interrupção instantânea se você começar a falar).
  - **Você falando (Push-to-Talk):** envia seu áudio direto para o `gemini-helium` (sem rodar Whisper no seu PC!). Funciona tanto dentro da partida quanto no **Champ Select / Lobby**.
- **Fair Play Riot Games:** não lê memória RAM do jogo, não injeta DLL, não clica/digita por você e **não rastreia cooldown de ultimate inimiga**.

---

## Instalação no Windows 11 (3 passos)

1. Tenha o **Python 3.11 ou superior** instalado ([python.org/downloads](https://www.python.org/downloads/) — marque **"Add python.exe to PATH"**).
2. Pegue uma chave gratuita do **Gemini Helium** em [aistudio.google.com/apikey](https://aistudio.google.com/apikey) (*Create API key*).
3. Dê duplo clique em **`instalar.bat`**. Ele cria o ambiente, instala as bibliotecas leves e abre o arquivo `.env` no Bloco de Notas para você colar sua `GEMINI_API_KEY` e salvar.

### Configuração importante no LoL (para enxergar a wave)
Dentro do League of Legends, vá em **Configurações → Vídeo → Modo de Janela** e selecione **`Sem Moldura` (Borderless)**. *(Em Tela Cheia Exclusiva o Windows bloqueia prints leves da tela.)*

---

## Como usar

1. Antes ou depois de abrir o LoL, dê duplo clique em **`iniciar_jarvis.bat`**.
2. Quando entrar numa partida (pode testar primeiro numa **Partida Personalizada contra Bots**), o Jarvis conecta sozinho.

### Atalhos padrão (configuráveis no `.env`)

| Ação | Atalho padrão | O que faz |
|---|---|---|
| **Falar com o Jarvis (Push-to-Talk)** | Segurar **`MOUSE4`** ou **`CAPSLOCK`** | Interrompe o Jarvis se ele estiver falando, grava sua pergunta e responde em ~1,5s olhando sua tela e partida (funciona também no Champ Select!). |
| **Olhar minha wave agora** | Toque em **`MOUSE5`** ou **`F8`** | Força uma análise imediata da wave e do minimapa (*puxar, freezar, recall ou rotacionar*). |
| **Silenciar modo proativo** | Toque em **`F9`** | Pausa/retoma os avisos automáticos (o Push-to-Talk continua funcionando normalmente). |

---

## Testes rápidos sem precisar abrir o LoL

Dê duplo clique em **`testar_jarvis.bat`** ou rode no terminal dentro do `.venv`:

```powershell
# 1. Testar voz PT-BR no fone
python -m jarvis_coach --test-voice

# 2. Conferir se o recorte do minimapa em 720p está perfeito (salva debug_lane.jpg e debug_minimap.jpg)
python -m jarvis_coach --test-capture

# 3. Testar microfone + resposta falada do Gemini Helium
python -m jarvis_coach --test-mic

# 4. Simular uma partida Mid (Ahri vs Yasuo) sem abrir o LoL
python -m jarvis_coach --simulate
```

---

## Ajustes úteis no `.env`

- **Trocar modelo:** `GEMINI_MODEL=gemini-helium` (padrão). Você pode trocar por `gemini-4-neon`, `gemini-4-carbon`, `gemini-3.8-flash` ou `gemini-3.5-flash-lite` em 1 linha.
- **Minimapa na esquerda:** mude `MINIMAP_SIDE=left`. Se sua escala do minimapa no HUD do LoL for maior ou menor que 100%, ajuste `MINIMAP_RATIO` (padrão `0.22`) e confira com `--test-capture`.
- **Menos ou mais avisos:** ajuste `LANE_CHECK_INTERVAL_S=35` e `MIN_PROACTIVE_GAP_S=25`.
- **Relatórios pós-jogo:** salvos automaticamente em `logs/partidas/` com **1 foco único** para a próxima partida.

---

## Rodando os testes automatizados

```bash
python -m unittest discover -s tests -v
```
