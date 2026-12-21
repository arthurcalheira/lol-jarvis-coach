# LoL Jarvis Coach v3.1

Seu **coach pessoal de League of Legends por voz em tempo real**, estilo **Jarvis do Homem de Ferro** com leitura tática de **Mid Lane Challenger** — projetado para rodar no **Windows 11 sem placa de vídeo dedicada (720p a 60 FPS)** usando **< 1% de 1 núcleo de CPU** e **custo R$ 0** no Free Tier do Google AI Studio.

---

## O que o Jarvis v3.1 faz por você

- **Voz natural de estúdio com jargões de LoL BR (`gemini-live-1` GA + `gemini-3.8-flash-lite-tts` — R$ 0):**
  - No modo Live (`~0,4s` TTFA), usa a voz **`Orus`** (ou qualquer uma das **107 vozes nativas `pt-BR`** via `--list-voices`) com **barge-in real (<10 ms)** e vocabulário customizado de LoL BR para entender e pronunciar termos como *wave, slow push, freeze, gank, ward, roam, spike, BORK, Cetro Vampírico* com naturalidade de Discord.
  - No modo Helium, simulação e fallback, sintetiza direto no **Gemini 3.8 Flash-Lite TTS** (com filtro de limpeza de chiado final e fade-out 15 ms), caindo automaticamente para `edge-tts` com **dicionário fonético LoL BR** (para vozes monolíngues) e Windows 11 SAPI offline — **nunca fica mudo**.
- **Failover automático contra picos de demanda (`503` / `429`):** se o `gemini-helium` oscilar em horário de pico, o cérebro alterna automaticamente para **`gemini-3.8-flash`** → **`gemini-3.5-flash-lite`** sem travar nem derrubar a partida.
- **Ferramentas locais (<2 ms) + Google Search grátis no Live:** durante a partida, o próprio `gemini-live-1` pode consultar ao vivo seu ouro/itens/wave/minimapa ou pesquisar runas e builds do patch atual no Google Search (incluído no Free Tier do Live 1).
- **Inteligência Mid Lane Challenger + Riot Data Dragon ao vivo (PT-BR):**
  - Baixa e cacheia automaticamente `pt_BR/champion.json` e `pt_BR/item.json` do patch atual da Riot (cobre todos os 170+ campeões e clientes em português como *Bardo*, *Nunu e Willump*).
  - Calcula o **relógio exato de waves e Waves de Canhão (Season 2026)**, janela do **1º gank (02:20–02:55)**, alerta imediato quando o **Mid inimigo bate nível 6 antes de você**, **próximo item / ouro exato que falta** baseado nos componentes do seu inventário, contra-itemização (RM/Armadura/anti-cura) e **troca Mid → Side lane** quando cai a primeira torre do Bot.
- **Rastreador local do minimapa a 2 FPS (~1,8 ms/quadro, ~0,36% CPU):** detecta anéis vermelhos ocos em qualquer escala de HUD (inclusive ganks duplos colados), identifica os 5 inimigos vivos com os ícones oficiais do Data Dragon e avisa no fone na hora se o jungler ou suporte inimigo aparecer no rio.
- **Visão 720p nítida com suporte automático a 2 monitores:** detecta e trava automaticamente a captura na **área útil exata da janela do LoL** (ou no **Monitor Principal `(0, 0)`** quando o jogo não está aberto) — nunca mistura o segundo monitor nem corta o minimapa errado, mesmo com escala 125%/150% do Windows 11. Compara 2 quadros (2,2s de intervalo) para enxergar a direção real dos minions (*puxar, slow push, crashar ou freezar*).
- **Personalizado para sua pool (Mono Irelia Mid + reservas Akali / Ahri):** configurado por padrão (`MAIN_CHAMPION=Irelia`, `BACKUP_CHAMPIONS=Akali,Ahri`). No Champ Select, se a Irelia for banida ou pega pelo inimigo, o Jarvis escolhe entre **Akali** e **Ahri** conforme a comp inimiga; dentro do jogo, calibra cada call para 4 stacks de passiva, corrida do nível 2, freeze pra pista longa de Q, 1º recall de **900g (Cetro Vampírico)** e spike de **BORK** na Irelia (ou playbooks próprios de Akali e Ahri).
- **Coach de Champ Select automático (LCU somente leitura):** detecta o draft automaticamente, dá dica de pick/runa/feitiço e prepara um **dossiê pré-jogo** para a partida.
- **Push-to-Talk (`MOUSE4` / `F6`) OU Mãos-Livres (`F7`):** pergunte qualquer coisa no meio da partida sem tirar a mão do teclado (VAD leve por RMS ~0,04% CPU com anti-eco).
- **Relatório pós-jogo automático:** salva resumo em `logs/partidas/` com 1 hábito concreto para a próxima partida.

---

## Impacto real no seu PC (medido via `--benchmark`)

Toda a IA roda nos servidores do Google (zero PyTorch, OpenCV, NumPy ou Whisper local):

| Componente local | Custo medido | Frequência |
|---|---|---|
| Rastreador do minimapa (BFS + NCC 12×12 + ±1px) | **1,88 ms / quadro** | 2 FPS (`3,8 ms/s`) |
| Captura & JPEG 720p (2 quadros + minimapa) | **38,3 ms** | 1× a cada 35s (só em foco) |
| VAD Mãos-Livres (energia RMS em array C) | **0,11 ms / bloco** | 15,6 blocos/s (se ligado) |
| Parser Live API + Motor Mid Challenger | **0,16 ms** | 1× a cada 1,5s |
| **Estimativa total em 1 núcleo de CPU** | **~0,67%** | **Praticamente 0 FPS perdidos** |

---

## 100% dentro das regras da Riot Games / Vanguard

O Jarvis atua estritamente como um **coach passivo** (igual a um amigo olhando sua tela):
- Lê apenas a **Live Client Data API oficial** (`https://127.0.0.1:2999/liveclientdata/allgamedata`) e o `lockfile` somente leitura do cliente (LCU) no Champ Select.
- Captura a tela passivamente (`mss`), localiza a janela do LoL via Win32 somente leitura (`FindWindowW`/`GetClientRect`) e usa `GetAsyncKeyState` sem hooks globais de teclado/mouse.
- **NÃO** lê memória RAM do jogo, **NÃO** injeta DLLs, **NÃO** envia cliques/teclas, **NÃO** adivinha névoa de guerra e **NÃO** rastreia cooldown de ultimate inimiga.

---

## Instalação rápida no Windows 11 (3 passos)

### 1. Instale Python 3.11+ (recomendado 3.12+)
Baixe em [python.org/downloads](https://www.python.org/downloads/) e marque **"Add python.exe to PATH"**.

### 2. Pegue sua chave grátis do Google AI Studio (R$ 0)
1. Acesse [aistudio.google.com/apikey](https://aistudio.google.com/apikey) com sua conta Google.
2. Clique em **Create API key** e copie a chave.
3. Os modelos padrão (**`gemini-live-1`**, **`gemini-3.8-flash-lite-tts`**, **`gemini-helium`**, **`gemini-3.8-flash`** e **`gemini-3.5-flash-lite`**) possuem **Free Tier gratuito (R$ 0, sem cartão de crédito)**.

### 3. Instale e teste com duplo clique
1. Baixe ou clone este repositório no seu PC.
2. Dê duplo clique em **`instalar.bat`** — ele verifica o Python 3.11+, cria o ambiente leve `.venv`, instala as dependências e abre o `.env` para você colar sua `GEMINI_API_KEY`.
3. No League of Legends, configure: **Vídeo → Modo de Janela → Sem Moldura (Borderless)** (obrigatório para captura leve em 720p sem tela preta).
4. Dê duplo clique em **`testar_jarvis.bat`** para validar CPU, monitores + recorte do minimapa (`debug_minimap.jpg`), voz Live e simulação.
5. Antes de puxar fila, dê duplo clique em **`iniciar_jarvis.bat`** e deixe o terminal minimizado (ou no segundo monitor!).
6. Sempre que sair uma atualização nova, basta dar duplo clique em **`atualizar.bat`** — ele baixa a última versão do GitHub em ~3 segundos preservando seu `.env` e `.venv`.

---

## Atalhos dentro da partida

| Atalho padrão | Ação |
|---|---|
| **`MOUSE4`** (botão lateral) ou **`F6`** | **Push-to-Talk:** segure para falar com o Jarvis (corta a fala dele na hora — barge-in) e solte para ouvir a resposta em ~0,4s |
| **`F7`** | **Mãos-Livres (ON/OFF):** fale *"Jarvis, dá pra voltar base agora?"* sem apertar botão |
| **`MOUSE5`** ou **`F8`** | **Olhar Wave Agora:** captura 2 quadros 720p da lane + minimapa e dá call imediata |
| **`F9`** | **Silenciar Proativos (ON/OFF):** pausa os avisos automáticos (suas perguntas por voz continuam funcionando) |
| **`Ctrl+C`** no terminal | Encerra o Jarvis com segurança |

> **Dica:** todos os atalhos, modelos (`COACH_MODE=live` ou `helium`), voz (`LIVE_VOICE_NAME=Orus` ou qualquer voz de `--list-voices`), `MINIMAP_RATIO`, `MINIMAP_SIDE=left` e volume podem ser ajustados no arquivo `.env`.

---

## Comandos úteis pelo terminal

```bat
.venv\Scripts\python.exe -m jarvis_coach                  :: Inicia o Jarvis (modo Live padrão)
.venv\Scripts\python.exe -m jarvis_coach --list-voices    :: Lista vozes estilo Jarvis + 107 vozes nativas pt-BR
.venv\Scripts\python.exe -m jarvis_coach --test-voice     :: Testa a voz PT-BR com jargões de LoL (Gemini 3.8 TTS)
.venv\Scripts\python.exe -m jarvis_coach --test-live      :: Testa conexão e latência em ms do Gemini Live 1
.venv\Scripts\python.exe -m jarvis_coach --test-capture   :: Lista monitores e salva debug_lane.jpg + debug_minimap.jpg
.venv\Scripts\python.exe -m jarvis_coach --test-mic       :: Grava 4s do microfone e testa pergunta por voz
.venv\Scripts\python.exe -m jarvis_coach --benchmark      :: Mede custo real de CPU/ms no seu PC
.venv\Scripts\python.exe -m jarvis_coach --simulate       :: Simula uma partida Mid (Irelia vs Yasuo) sem abrir o LoL
.venv\Scripts\python.exe -m jarvis_coach --mode helium    :: Força modo Gemini Helium Streaming
```

---

## Ajuste fino no primeiro dia (se precisar)

- **Setup com 2 monitores:** o Jarvis detecta automaticamente a janela do League of Legends em qualquer monitor (ou usa o Monitor Principal em `(0, 0)` quando o LoL não está aberto). Você pode deixar o terminal do Jarvis aberto no segundo monitor para acompanhar as falas escritas sem atrapalhar a captura!
- **Quer testar outra voz:** rode `--list-voices`, escolha um nome/ID e troque `LIVE_VOICE_NAME=` no `.env` (vale tanto pro modo Live quanto pro Gemini 3.8 TTS!).
- **`debug_minimap.jpg` cortou o minimapa grande ou pequeno demais:** ajuste `MINIMAP_RATIO` no `.env` (padrão `0.22`; teste `0.20` ou `0.26` conforme sua escala de minimapa no LoL) e rode `--test-capture` novamente com o LoL aberto em *Sem Moldura*.
- **Minimapa na esquerda:** coloque `MINIMAP_SIDE=left` no `.env`.
- **Microfone muito sensível no Mãos-Livres (`F7`):** aumente `VAD_ENERGY_MULTIPLIER=3.2` no `.env` ou use o Push-to-Talk (`MOUSE4`/`F6`), que tem zero falsos disparos mesmo com teclado mecânico.
- **LoL instalado em outro disco (fora de `C:\Riot Games\League of Legends`):** informe o caminho em `LOL_INSTALL_DIR=` no `.env` para ativar o Champ Select automático.
