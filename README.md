# LoL Jarvis Coach v4.7

Seu **coach pessoal de League of Legends por voz em tempo real**, estilo **Jarvis do Homem de Ferro** com leitura tática de **Mid Lane Challenger** — projetado para rodar no **Windows 11 sem placa de vídeo dedicada (720p a 60 FPS)** usando pouca CPU e RAM e **custo R$ 0** no Free Tier do Google AI Studio.

---

## O que o Jarvis v4.7 faz por você

- **Voz natural de estúdio com jargões de LoL BR (`gemini-live-1` GA + `gemini-3.8-flash-lite-tts` — R$ 0):**
  - No modo Live (`~0,4s` TTFA), usa a voz **`Orus`** (ou qualquer uma das **107 vozes nativas `pt-BR`** via `--list-voices`) com **barge-in real (<10 ms)** e vocabulário customizado de LoL BR para entender e pronunciar termos como *wave, slow push, freeze, gank, ward, roam, spike, BORK, Cetro Vampírico* com naturalidade de Discord.
  - No modo Helium, simulação e fallback, sintetiza direto no **Gemini 3.8 Flash-Lite TTS** (com filtro de limpeza de chiado final e fade-out 15 ms), caindo automaticamente para `edge-tts` com **dicionário fonético LoL BR** (para vozes monolíngues) e Windows 11 SAPI offline — **nunca fica mudo**.
- **Failover automático contra picos de demanda (`503` / `429`):** se o `gemini-helium` oscilar em horário de pico, o cérebro alterna automaticamente para **`gemini-3.8-flash`** → **`gemini-3.5-flash-lite`** sem travar nem derrubar a partida.
- **Ferramentas locais (<2 ms) + Google Search grátis no Live:** durante a partida, o próprio `gemini-live-1` pode consultar ao vivo seu ouro/itens/wave/minimapa ou pesquisar runas e builds do patch atual no Google Search (incluído no Free Tier do Live 1).
- **Inteligência Mid Lane Challenger + Riot Data Dragon ao vivo (PT-BR):**
  - Baixa e cacheia automaticamente `pt_BR/champion.json` e `pt_BR/item.json` do patch atual da Riot (cobre todos os 170+ campeões e clientes em português como *Bardo*, *Nunu e Willump*).
  - Calcula o **relógio exato de waves e Waves de Canhão (Season 2026)**, janela do **1º gank (02:20–02:55)**, alerta imediato quando o **Mid inimigo bate nível 6 antes de você**, **próximo item / ouro exato que falta** baseado nos componentes do seu inventário, contra-itemização (RM/Armadura/anti-cura) e **troca Mid → Side lane** quando cai a primeira torre do Bot.
- **Olha a tela antes de falar (com chave do Claude):** se há inimigo perto de você na hora de uma call de macro, um modelo rápido olha a tela e diz se você está lutando ou já fazendo aquilo. Se estiver, ele fica quieto e anota no log. Sem inimigo perto, a call sai na hora.
- **Base e Nexus primeiro:** com inimigos na sua base, nenhum outro assunto é falado.
- **Um item por vez, avisado na hora:** ele diz qual é o próximo item e avisa no momento em que seu ouro fecha. Se você disser "próximo item é Infinity Edge", passa a valer a sua escolha.
- **Teamfight pelo minimapa:** vê quando junta gente dos dois times, diz se vale ir e fica quieto se você já está nela.
- **Farm e visão:** avisa quando seu farm cai, quando seu placar de visão para de subir e quando você esquece a sentinela de controle na bolsa.
- **Quase silêncio quando você morre:** só diz a compra, em poucas palavras. Se quiser que ele diga o que deu errado em cada morte, coloque `DEATH_CALLS=true` no `.env`.
- **Serve para outras rotas:** ele percebe em qual rota você está nesta partida e fala os nomes dos itens na língua do seu jogo.
- **Calls prontas, sem IA no meio:** luta ganha ou perdida, objetivo, item do inimigo, ouro parado e janela de objetivo saem de frases montadas com os números exatos do jogo. São ditas na hora e não têm como trocar quem morreu ou qual torre está de pé.
- **Estrategista em segundo plano:** o Gemini Helium com raciocínio alto lê a partida inteira a cada ~90 s (quem carrega, quem é pego sozinho, se a vantagem cresce ou some) e deixa calls de macro preparadas, cada uma com sua condição. O programa solta a frase quando a condição acontece. Opcional e **pago**: colando uma chave da Anthropic em `JARVIS_CLAUDE_API_KEY` no `.env`, o Claude faz essa análise no lugar do Gemini, com limite de gasto por partida (`JARVIS_CLAUDE_MAX_USD_PER_MATCH`, padrão US$ 1). Se ele falhar ou o limite acabar, o Gemini assume.
- **Escolher quem faz a análise de macro:** sem chave do Claude, é o Gemini Helium (grátis). Com a chave, `JARVIS_CLAUDE_MODEL=opus` ou `sonnet` no `.env`. A tela de abertura mostra qual está ativo.
- **Guia de macro por situação:** o Jarvis recebe só as regras que valem agora: fase do jogo, time na frente ou atrás, gente a mais ou a menos, base aberta e o papel do seu campeão.
- **Filtro de fatos:** resposta de IA que contradiz o jogo ("recua" com você morto, "defende a base" com as torres de pé) é barrada antes de ser falada nos avisos automáticos.
- **Memória da partida inteira:** quem te matou e quantas vezes, lutas ganhas e perdidas, objetivos, torres, itens fechados, onde o jungler foi visto e o que vocês conversaram. Se a conexão cair ou o Jarvis for reiniciado, os acontecimentos voltam sozinhos. Pode perguntar: *"quantas vezes o Yasuo me matou?"*
- **Sabe em que fase o jogo está:** freeze, recall de canhão e nível 6 só existem na fase de rotas. Depois da 1ª torre do Mid (ou dos 14 min) as calls viram macro: agrupar, disputar ou ceder objetivo, side lane, death timers.
- **Cala a boca na teamfight:** detecta luta pelos abates e pela sua vida caindo, segura os avisos e comenta depois. Só um gank chegando passa.
- **Rastreador do minimapa a 2 fotos por segundo:** só diz que alguém está *vindo pro Mid* quando a distância realmente cai em vários quadros seguidos, só diz *Mid livre* quando seu oponente está morto, e fica quieto quando não tem certeza de quem é. Descobre sozinho o tamanho e o lado do minimapa. Também acha **você e seus aliados** (borda azul e centro da câmera), então sabe se você está no meio de uma luta mesmo antes de levar dano.
- **Visão 720p nítida com suporte automático a 2 monitores:** detecta e trava automaticamente a captura na **área útil exata da janela do LoL** (ou no **Monitor Principal `(0, 0)`** quando o jogo não está aberto) — nunca mistura o segundo monitor nem corta o minimapa errado, mesmo com escala 125%/150% do Windows 11. Compara 2 quadros (1,2s de intervalo) para enxergar a direção real dos minions (*puxar, slow push, crashar ou freezar*).
- **Personalizado para sua pool (Mono Irelia Mid + reservas Akali / Ahri):** configurado por padrão (`MAIN_CHAMPION=Irelia`, `BACKUP_CHAMPIONS=Akali,Ahri`). No Champ Select, se a Irelia for banida ou pega pelo inimigo, o Jarvis escolhe entre **Akali** e **Ahri** conforme a comp inimiga; dentro do jogo, calibra cada call para 4 stacks de passiva, corrida do nível 2, freeze pra pista longa de Q, 1º recall de **900g (Cetro Vampírico)** e spike de **BORK** na Irelia (ou playbooks próprios de Akali e Ahri).
- **Coach de Champ Select automático (LCU somente leitura):** detecta o draft automaticamente, dá dica de pick/runa/feitiço e prepara um **dossiê pré-jogo** para a partida.
- **Push-to-Talk (`MOUSE4` / `F6`) OU Mãos-Livres (`F7`):** pergunte qualquer coisa no meio da partida sem tirar a mão do teclado (VAD leve por RMS ~0,04% CPU com anti-eco).
- **Relatório pós-jogo automático:** salva resumo em `logs/partidas/` com 1 hábito concreto para a próxima partida.
- **Log completo de cada partida:** `logs/partidas/*_log.txt` mostra o que o Jarvis sabia, o que falou, quanto demorou e qual modelo respondeu (guarda as últimas 20). Ao lado ficam 4 recortes do minimapa, que ajudam a melhorar o rastreador. Falou besteira? É esse arquivo que explica por quê.

---

## Impacto no PC

Toda a IA roda nos servidores do Google. Números do `--benchmark` em um servidor Linux; rode no seu PC para ver os seus:

| Componente local | Custo medido | Frequência |
|---|---|---|
| Rastreador do minimapa | **~0,5 a 2 ms / foto** (até ~4 ms com 5 inimigos colados) | 2 por segundo na fase de rotas, 1 depois |
| Compressão da tela 720p (2 quadros + minimapa) | **~14 ms** | 1× a cada 60 s ou mais |
| VAD Mãos-Livres | **~0,05 ms / bloco** | 15,6 blocos/s (se ligado) |
| Parser Live API + tática | **~0,1 ms** | 1× por segundo |
| RAM do Jarvis com voz carregada | **~95 MB** | constante |

O custo de *tirar* a foto depende do seu Windows e aparece no `testar_jarvis.bat`. Se o jogo ainda travar, use `ENABLE_VISION=false` no `.env`: some toda a captura de tela e o resto continua funcionando.

### Tela Cheia ou Sem Moldura?

- **Tela Cheia** é suportada: o Jarvis percebe sozinho e usa a captura nativa do Windows (Desktop Duplication). Ela ocupa um pouco mais de RAM e é carregada só nesse modo.
- Se a captura falhar, o Jarvis avisa por voz uma vez e segue sem visão. Nesse caso use **Sem Moldura** com a área de trabalho do Windows em **1280x720**, que fica perto do desempenho da Tela Cheia.
- Para conferir: abra uma partida de treino em Tela Cheia, rode `testar_jarvis.bat` e volte para o jogo na contagem de 8 segundos.

---

## 100% dentro das regras da Riot Games / Vanguard

O Jarvis atua estritamente como um **coach passivo** (igual a um amigo olhando sua tela):
- Lê apenas a **Live Client Data API oficial** (`https://127.0.0.1:2999/liveclientdata/allgamedata`) e o `lockfile` somente leitura do cliente (LCU) no Champ Select.
- Captura a tela passivamente (`mss`, ou Desktop Duplication do Windows em Tela Cheia), localiza a janela do LoL via Win32 somente leitura (`FindWindowW`/`GetClientRect`) e usa `GetAsyncKeyState` sem hooks globais de teclado/mouse.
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
3. No League of Legends, jogue em **Tela Cheia** ou **Sem Moldura** (veja [qual usar](#tela-cheia-ou-sem-moldura)).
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

> **Dica:** todos os atalhos, modelos (`COACH_MODE=live` ou `helium`), voz (`LIVE_VOICE_NAME=Orus` ou qualquer voz de `--list-voices`), ritmo dos avisos (`MIN_PROACTIVE_GAP_S`) e volume podem ser ajustados no arquivo `.env`.

---

## Comandos úteis pelo terminal

```bat
.venv\Scripts\python.exe -m jarvis_coach                  :: Inicia o Jarvis (modo Live padrão)
.venv\Scripts\python.exe -m jarvis_coach --list-voices    :: Lista vozes estilo Jarvis + 107 vozes nativas pt-BR
.venv\Scripts\python.exe -m jarvis_coach --test-voice     :: Testa a voz PT-BR com jargões de LoL (Gemini 3.8 TTS)
.venv\Scripts\python.exe -m jarvis_coach --test-live      :: Testa conexão e latência em ms do Gemini Live 1
.venv\Scripts\python.exe -m jarvis_coach --test-capture   :: Testa a captura (Tela Cheia ou não) e acha o minimapa
.venv\Scripts\python.exe -m jarvis_coach --test-mic       :: Grava 4s do microfone e testa pergunta por voz
.venv\Scripts\python.exe -m jarvis_coach --test-claude    :: Testa a chave do Claude com 1 análise (gasta centavos)
.venv\Scripts\python.exe -m jarvis_coach --benchmark      :: Mede custo real de CPU/ms no seu PC
.venv\Scripts\python.exe -m jarvis_coach --simulate       :: Simula uma partida Mid (Irelia vs Yasuo) sem abrir o LoL
.venv\Scripts\python.exe -m jarvis_coach --mode helium    :: Força modo Gemini Helium Streaming
```

---

## Ajuste fino no primeiro dia (se precisar)

- **Setup com 2 monitores:** o Jarvis detecta automaticamente a janela do League of Legends em qualquer monitor (ou usa o Monitor Principal em `(0, 0)` quando o LoL não está aberto). Você pode deixar o terminal do Jarvis aberto no segundo monitor para acompanhar as falas escritas sem atrapalhar a captura!
- **Quer testar outra voz:** rode `--list-voices`, escolha um nome/ID e troque `LIVE_VOICE_NAME=` no `.env` (vale tanto pro modo Live quanto pro Gemini 3.8 TTS!).
- **Tamanho do minimapa:** é detectado sozinho no começo da partida. Se o log disser que não reconheceu, ajuste `MINIMAP_RATIO` (e `MINIMAP_SIDE=left`, se for o caso) até o `debug_minimap.jpg` do `testar_jarvis.bat` mostrar só o minimapa.
- **Jarvis errando campeão ou lugar no minimapa:** ligue `MINIMAP_DEBUG=true`, jogue uma partida e guarde a pasta `logs/minimapa`. São recortes só do minimapa, que mostram o que ele viu e permitem corrigir.
- **Microfone muito sensível no Mãos-Livres (`F7`):** aumente `VAD_ENERGY_MULTIPLIER=3.2` no `.env` ou use o Push-to-Talk (`MOUSE4`/`F6`), que tem zero falsos disparos mesmo com teclado mecânico.
- **LoL instalado em outro disco (fora de `C:\Riot Games\League of Legends`):** informe o caminho em `LOL_INSTALL_DIR=` no `.env` para ativar o Champ Select automático.
