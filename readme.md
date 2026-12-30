# Jarvis

Assistente pessoal de inteligência artificial multiplataforma (Windows, macOS e Linux) com interação por voz em tempo real, visão computacional, controle do computador, memória local persistente, agentes especialistas e aplicativo móvel conectado ao seu PC.

---

## Visão Geral

O **Jarvis** centraliza toda a execução, memória, histórico, rotinas, integrações e chaves de API diretamente no seu computador. Ele pode operar com **Gemini Live** (áudio bidirecional em tempo real) ou com modelos locais/compatíveis com OpenAI (como Ollama, LM Studio, llama.cpp e vLLM), além de transcrição local via Whisper e síntese de voz local/remota.

---

## Funcionalidades Principais

### 1. Interface Desktop e Visual 3D
- **Tema escuro unificado** (`#07090f`, Indigo `#6366f1` e Sky Cyan `#38bdf8`), com paleta dinâmica ajustável ao vivo.
- **Face 3D Holográfica** (`core/avatar.py`): iluminação Blinn-Phong com luz principal, preenchimento suave, borda Fresnel, aura volumétrica em dois tons, olhos em camadas com reflexo especular e sincronização labial.
- **Reator Arc Core 3D** (`gui/reactor.py`): esfera de plasma com refração, bloom atmosférico, três anéis giroscópicos, anel interno pulsante reativo ao áudio, partículas em profundidade e marcadores orbitais com rastro.
- **Tela de Login da API do Gemini Live** (`SetupOverlay`): configuração inicial da chave da API ou opção de uso com modelo local.
- **Menus reorganizados por contexto**:
  - **Configurações**: *Conexão* (`CONEXÃO REMOTA`, Agentes & Integrações), *Assistente & Memória* (Idioma do Sistema, Memória, Personalizar, Dispositivos de Áudio, Motor & Provedores) e *Sistema & Segurança* (Plugins, Ajustes de Plugins, PIN de Desbloqueio, Auto-Start, Atalho na Área de Trabalho).
  - **Controles**: *Voz & Conversa* (Wake Word, Acordar/Dormir, Push-to-Talk), *Exibição* (Alternar Face/Reator, Tela Cheia `[F11]`) e *Diário* (Resumo Matinal).
- **HUD de apoio**: painéis de conteúdo, quizzes interativos, revisões estruturadas, reprodutor de vídeo local/URL/YouTube, métricas de sistema (CPU, RAM, GPU, disco, rede) e bloqueio por PIN/rosto.

### 2. Idioma Unificado (Sistema + Comando de Voz)
- Seletor único com os **30 idiomas suportados por comando de voz** (`core/speech_languages.py`): `ar`, `da`, `de`, `el`, `en`, `es`, `fi`, `fr`, `he`, `hi`, `id`, `it`, `ja`, `km`, `ko`, `lo`, `ms`, `my`, `nl`, `no`, `pl`, `pt`, `ru`, `sv`, `sw`, `th`, `tl`, `tr`, `vi`, `zh`.
- Alterar o idioma nas configurações do desktop ou do aplicativo móvel atualiza simultaneamente `ui_language` e `conversation_language`, mantendo a interface e o reconhecimento/resposta de voz sempre no mesmo idioma.

### 3. Aplicativo Móvel (PWA + APK Android)
Conecte o celular ao **Jarvis** pela rede local ou pela internet, mantendo **toda a memória, histórico, rotinas, tarefas ensinadas e chaves de IA exclusivamente no PC**:

- **5 abas integradas**:
  1. **HUD**: núcleo interativo com 4 visuais (`Reactor Core`, `Pulse Orb`, `Holo Ring`, `Minimal`), ditado por voz, modo mãos-livres, leitura em voz alta das respostas, chat sincronizado via WebSocket e atalhos rápidos.
  2. **Visão**: câmera ao vivo (traseira/frontal alternável) e envio de fotos para análise no PC (`POST /api/phone/snapshot`).
  3. **Memória**: consulta, busca, adição e remoção de memórias direto no `long_term.json` do PC (com bloqueio automático de senhas, tokens, códigos e números de cartão), além do status de tarefas em segundo plano.
  4. **Rotinas & Tarefas Ensinadas**: criação, execução e exclusão de rotinas multi-etapas (`memory/phone_routines.json`) e macros ensinadas (`memory/phone_taught.json`).
  5. **Ajustes**: status da conexão/túnel, seletor dos 30 idiomas sincronizado com o PC, opções de voz, aparência/temas (`Indigo`, `Cyan`, `Emerald`, `Amber`) e desconexão segura.
- **APK Android assinado — Jarvis Companion** (`android_app/jarvis-companion.apk`, pacote `com.jarvis.companion`, Android 8.0+, `minSdkVersion 26`, `targetSdkVersion 34`, assinatura v2/v3).
- **Download direto (Jarvis Companion)**: https://raw.githubusercontent.com/otaviohls97/Jarvis-v1/main/android_app/jarvis-companion.apk
- **APK Android assinado — Jarvis Creator (Nível 5 + Gemma + sync LWW)** (`android_creator/jarvis-creator.apk`, pacote `com.jarvis.creator`, instalável em paralelo com o Companion):
  - **Download direto (Jarvis Creator)**: https://raw.githubusercontent.com/otaviohls97/Jarvis-v1/main/android_creator/jarvis-creator.apk
  - Espelha todos os comandos, diretrizes e permissões de Nível 5 do Jarvis PC, utiliza **Gemma (`gemma-4-E4B-it-Q4_K_M`)** no lugar do Ollama (download e configuração automáticos após inserir a API do Google) e mescla memória simultaneamente com o PC via `POST /api/creator/sync`.
- **Recompilar os APKs localmente**:
  ```bash
  bash android_app/build_apk.sh
  bash android_creator/build_apk.sh
  ```

### 4. Conexão Remota Privada
- **Tela `CONEXÃO REMOTA` no desktop**: exibe o QR code de pareamento, o endereço do servidor, a **chave de pareamento revogável** com botão **`COPIAR CHAVE`** e o código temporário para navegador.
- **Acesso pela internet sem abrir portas no roteador**:
  - **Tailscale Serve (recomendado)**: endereço HTTPS privado `https://<pc>.<tailnet>.ts.net` restrito à sua conta.
  - **Cloudflare Quick Tunnel (opcional)**: túnel temporário `https://*.trycloudflare.com` (logs em `logs/cloudflared.log`).
- **Segurança do canal móvel**:
  - Chave revogável armazenada em `config/phone.key` (permissão `0600`, ignorada no Git).
  - Verificação em tempo constante via header `X-Jarvis-Phone`.
  - Link de pareamento usando fragmento `#key=` (nunca enviado em requisições HTTP GET).
  - Validação de origem para requisições encaminhadas por túnel/proxy e encerramento imediato de sessões WebSocket revogadas.
- **CLI de pareamento**:
  ```bash
  python -m core.phone_link pair --tailscale --port 8000
  python -m core.phone_link pair --cloudflared --port 8000
  python -m core.phone_link status
  python -m core.phone_link unpair
  ```

### 5. Controle do Computador e Automação
- **Aplicativos e janelas** (`actions/open_app.py`, `actions/window_control.py`, `actions/computer_control.py`): abrir programas pelo nome, minimizar, restaurar, maximizar, ajustar à esquerda/direita, focar, mover entre monitores e encerrar aplicativos (sem afetar o próprio processo do Jarvis).
- **Configurações do sistema** (`actions/computer_settings.py`, `actions/system_monitor.py`): volume, brilho, monitoramento de recursos e diagnósticos.
- **Navegador e web** (`actions/browser_control.py`, `actions/web_search.py`, `actions/youtube_video.py`, `actions/flight_finder.py`, `actions/weather_report.py`): automação com Playwright, busca web, previsão do tempo, voos e transcrição/resumo de vídeos.
- **Arquivos e documentos** (`actions/file_controller.py`, `actions/file_processor.py`, `actions/local_file_search.py`, `actions/_document_memory.py`): busca local indexada, leitura de PDF, DOCX, PPTX e XLSX, exclusão recuperável (`send2trash`) e memória de documentos.
- **Visão de tela e câmera** (`actions/screen_processor.py`, `core/screenview.py`, `core/screenact.py`): captura, leitura de elementos de tela e interação guiada com confirmações.
- **Produtividade e automação proativa** (`actions/reminder.py`, `actions/routines.py`, `actions/proactive.py`, `core/briefing.py`): lembretes, rotinas automatizadas e resumo matinal.

### 6. Memória Local Persistente
- **Memória de longo prazo** (`memory/memory_manager.py`): organizada por categorias (`identity`, `preferences`, `projects`, `relationships`, `wishes`, `notes`) em `memory/long_term.json`, com busca sob demanda e orçamento controlado no prompt.
- **Memória associativa** (`memory/associative_memory.py`): vincula fatos, resumos de sessão e histórico de conversas para visualização e recuperação.
- **Memória isolada por agente** (`memory/agent_memory.py`): notas separadas por perfil especialista em SQLite local.
- **Memória de documentos**: indexação local incremental de arquivos consultados.

### 7. Agentes Especialistas, Multiagentes e Programação
- **Perfis especialistas** (`agents/*.md`): `general`, `researcher`, `secretary`, `sales`, `market`, `marketing`, `media` e `supervisor`.
- **Motor de tarefas em segundo plano** (`core/tasks/`, `actions/background_tasks.py`, `actions/background_monitor.py`): execução assíncrona com controles individuais por agente (`gui/agent_control_panel.py`).
- **Orquestração multiagente nativa em Python puro**:
  - Centralizada em `core/team_workflow.py` (`asyncio`, `dataclasses`, `json`, `logging` — **zero** dependências externas como LangGraph ou CrewAI e **zero** telemetria).
  - Ponto de entrada unificado em `actions/team_runner.py` (com aliases de compatibilidade em `actions/langgraph_team.py` e `actions/crewai_team.py`).
  - Suporta modos **sequencial**, **paralelo** e **delegação controlada (handoff)** pelo supervisor, com limite de iterações (`max_iterations`), timeout por etapa, cancelamento limpo e respeito obrigatório ao `core/security_gate.py` (RBAC + BYOK) e à camada `providers/`.
- **Apoio ao desenvolvimento** (`actions/code_helper.py`, `actions/dev_agent.py`, `core/python_coder.py`): geração, análise e execução controlada de código.

### 8. Integrações e Comunicação
- **Telegram**: comandos remotos autorizados por par `user_id:chat_id` (`core/telegram_commands.py`), comandos por voz com transcrição local Whisper e confirmação (`core/telegram_voice.py`) e suporte opcional a chamadas em grupo (`core/telegram_calls.py`, `requirements-telegram-calls.txt`).
- **WhatsApp (Meowcaller sidecar em Go)**: integração local de mensagens e chamadas (`integrations/meowcaller/`, `core/whatsapp_commands.py`, `core/whatsapp_runtime.py`).
- **Serviços e automações locais**: `n8n` (`actions/n8n_workflow.py`, `core/n8n_service.py`), `Chatwoot` (`actions/chatwoot.py`), `Postiz` (`actions/postiz.py`), `OpenClaw` (`actions/openclaw_message.py`), `GPT Researcher` (`actions/gpt_researcher.py`), `TradingAgents` (`actions/trading_agents.py`), `MoneyPrinter` (`actions/moneyprinter.py`) e `HotClip` (`actions/hotclip.py`), com painéis embutidos na interface (`gui/integrations_panel.py`, `gui/local_agents_panel.py`).

### 9. Plugins e Provedores Flexíveis
- **Sistema de plugins drop-in** (`core/plugin_loader.py`, `plugins/_template.py`): qualquer arquivo `plugins/<nome>.py` (sem `_` inicial) é descoberto e carregado automaticamente, com execução em worker threads sem tocar widgets Qt.
- **Provedores intercambiáveis** (`providers/`):
  - **LLM**: Gemini Live, Ollama, LM Studio, llama.cpp, vLLM, OpenAI, Groq, DeepSeek, OpenRouter e outros endpoints compatíveis com OpenAI.
  - **STT**: Whisper local (`faster-whisper`).
  - **TTS**: Gemini, Piper (opcional), ElevenLabs e voz nativa do sistema.
- **Wake word local** (opcional): `openwakeword`.

---

## Segurança e Armazenamento de Segredos

- **Criptografia em repouso** (`core/secretstore.py` integrado a `memory/config_manager.py`):
  - **Windows**: DPAPI no escopo do usuário.
  - **Linux/macOS**: AES-256-GCM com chave gerenciada pelo keyring do sistema operacional (`core/oskey.py`) ou arquivo privado `0600`.
  - Protege automaticamente `gemini_api_key`, tokens de bots/integrações e chaves de provedores em `config/api_keys.json` (com permissão `0600` no POSIX).
  - Migração idempotente de arquivos legados em texto puro via `memory.config_manager.protect_stored_secrets()`.
- **Proteção contra vazamento**: arquivos sensíveis (`config/api_keys.json`, `config/phone.key`, `config/rbac_users.json`, `config/user_api_keys.json`, `config/certs/`, `models/voice/`, `logs/security_audit.jsonl`, `memory/long_term.json`, `memory/phone_*.json`) estão no `.gitignore`.
- **Bloqueio de segredos na memória**: o aplicativo móvel bloqueia automaticamente o salvamento de senhas, tokens, códigos de verificação e números de cartão.
- **Bloqueio de tela e confirmações**: suporte a PIN de desbloqueio (`core/inputlock.py`), reconhecimento facial local (`models/face/`) e confirmações explícitas para ações sensíveis (`core/confirm.py`).

### Controle de Acesso (RBAC — Níveis 1 a 5), BYOK e Autenticação em Duas Etapas
- **Arquitetura**:
  - `core/access_levels.py`: enum hierárquico (`LEVEL_1` a `LEVEL_5`) e mapeamento de permissões para todas as ferramentas de `actions/` e `agents/` (ferramentas desconhecidas adotam *fail-closed* exigindo Nível 5).
  - `core/voice_id.py`: biometria vocal offline multiusuário com perfis armazenados localmente em `models/voice/` (referenciados em `config/rbac_users.json`), contador de até **3 tentativas** de login por voz e verificação criptográfica de assinatura EC P-256/RSA.
  - `core/security_gate.py`: middleware central *fail-closed* com validação contínua de locutor, sessões sem expiração automática por inatividade (encerradas apenas por bloqueio/troca manual), resolução dinâmica de chaves BYOK e log local de auditoria sanitizado (`logs/security_audit.jsonl`).
- **Isolamento de tokens por usuário (BYOK — Bring Your Own Key)**:
  - No cadastro ou na aba **Ajustes** do app móvel há um atalho direto para o **Google AI Studio** (`https://aistudio.google.com/apikey`) e um campo seguro para enviar a `gemini_api_key` individual uma única vez.
  - Cada chave é armazenada criptografada via `core/secretstore.py` (DPAPI no Windows ou AES-256-GCM com keyring no Linux/macOS) em `config/user_api_keys.json` sob `user_keys.<user_id>.gemini_api_key`.
  - A chave principal do Jarvis fica restrita exclusivamente ao **Nível 5**. Usuários de Níveis 1–4 sem chave própria são automaticamente restringidos a modelos locais (Ollama/LM Studio para Nível 2+) ou bloqueados para chamadas remotas pagas (Nível 1), sem jamais consumir a chave do criador.
- **Fallback biométrico Android**: após 3 falhas de reconhecimento por voz no aplicativo móvel (`android_app/jarvis-companion.apk`), o app aciona automaticamente a API nativa `BiometricPrompt` vinculada a uma chave EC P-256 no **Android Keystore** para assinar um desafio único emitido pelo PC — sem nunca exportar a imagem bruta da impressão digital.
- **Hierarquia de níveis**:
  - **Nível 1**: perguntas e respostas gerais, busca na web, previsão do tempo, voos e resumo de vídeos.
  - **Nível 2**: herda Nível 1 + execução local/offline (Ollama/LM Studio), busca/leitura de documentos locais e agentes especialistas em modo leitura/análise.
  - **Nível 3**: herda Níveis 1–2 + comunicação externa (Instagram/Postiz, WhatsApp/Meowcaller, Telegram), respeitando lista opcional de contatos permitidos (`allowed_contacts`).
  - **Nível 4**: herda Níveis 1–3 + criação/gestão de projetos, geração/execução controlada de código, orquestração multiagente (LangGraph/CrewAI), rotinas e workflows n8n.
  - **Nível 5**: acesso completo (criador) — cofre de segredos (`core/secretstore.py`), memória de longo prazo, cadastro/remoção de usuários RBAC, dispositivos pareados, configurações de segurança e controle irrestrito do computador com confirmações para ações destrutivas.
- **Auditoria**: todas as sessões ativas, tentativas de login, falhas vocais, acionamentos do fallback biométrico, bloqueios manuais, acessos negados e ações executadas nos Níveis 3, 4 e 5 são registrados em `logs/security_audit.jsonl` sem expor segredos, áudios brutos ou assinaturas.

---

## Instalação e Execução

### Requisitos
- Python **3.11+** (recomendado 3.12)
- Opcional: Go **1.25+** para o sidecar `integrations/meowcaller`
- Opcional: Tailscale ou `cloudflared` para acesso móvel privado pela internet

### Passo a passo
```bash
git clone https://github.com/otaviohls97/Jarvis-v1.git
cd Jarvis-v1
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Dependências opcionais adicionais:
- `requirements-python-coder.txt` (programador Python desktop isolado)
- `requirements-telegram-calls.txt` (suporte nativo a chamadas no Telegram)

---

## API Móvel (`dashboard/phone_api.py`)

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/phone` | Interface web/PWA do aplicativo móvel |
| `GET` | `/api/phone/status` | Status da conexão, transporte e origem da memória (`jarvis-pc`) |
| `POST` | `/api/phone/pair` | Gera/retorna chave de pareamento (somente local/admin) |
| `POST` | `/api/phone/unpair` | Revoga a chave e encerra túneis gerenciados (somente local/admin) |
| `POST` | `/api/phone/tunnel` | Inicia/para túnel Tailscale ou Cloudflare (somente local/admin) |
| `POST` | `/api/phone/command` | Envia comando de texto/voz ao PC |
| `POST` | `/api/phone/snapshot` | Envia foto da câmera para análise no PC |
| `GET` / `DELETE` | `/api/phone/history` | Lista ou limpa o histórico sincronizado no PC |
| `GET` / `POST` | `/api/phone/memory` | Lista, busca ou adiciona fato em `long_term.json` |
| `DELETE` | `/api/phone/memory/{category}/{key}` | Remove fato da memória no PC |
| `GET` / `POST` | `/api/phone/routines` | Lista ou salva rotina no PC |
| `DELETE` | `/api/phone/routines/{id}` | Remove rotina |
| `POST` | `/api/phone/routines/{id}/run` | Executa todos os passos da rotina no PC |
| `GET` / `POST` | `/api/phone/taught` | Lista ou salva tarefa ensinada no PC |
| `DELETE` | `/api/phone/taught/{id}` | Remove tarefa ensinada |
| `POST` | `/api/phone/taught/{id}/run` | Envia execução da tarefa ensinada ao PC |
| `GET` / `POST` | `/api/phone/languages` / `/api/phone/language` | Lista e sincroniza os 30 idiomas de interface e voz |
| `POST` | `/api/phone/sync` | Sincronização bidirecional (memórias, eventos e tarefas móveis ⇄ agenda, tarefas em execução/concluídas e memórias do PC) |
| `POST` | `/api/creator/sync` | Mesclagem simultânea LWW de memória, eventos e tarefas entre **Jarvis PC** e **Jarvis Creator** (Gemma, Nível 5) |
| `GET` / `DELETE` | `/api/phone/voice-id/status` / `/api/phone/voice-id` | Consulta ou remove a biometria por voz (Voice ID) local |
| `POST` | `/api/phone/voice-id/enroll` / `verify` / `toggle` | Cadastra amostra de voz, verifica locutor ou ativa/desativa Voice ID |
| `GET` | `/api/phone/auth/levels` / `/api/phone/auth/session` | Lista os 5 níveis RBAC ou consulta a sessão ativa |
| `POST` | `/api/phone/auth/enroll` | Cadastra usuário com nível, Voice ID e chave pública biométrica (Nível 5 ou inicial) |
| `POST` | `/api/phone/auth/voice-login` | Valida tentativa de login por voz (até 3 tentativas antes do fallback) |
| `POST` | `/api/phone/auth/biometric-fallback` | Valida desafio assinado pela digital no Android Keystore após 3 falhas de voz |
| `POST` | `/api/phone/auth/api-key` | Cadastra, atualiza ou remove a `gemini_api_key` individual (BYOK) criptografada no `secretstore.py` |
| `POST` | `/api/phone/auth/lock` | Bloqueia/encerra manualmente a sessão ativa |
| `GET` / `DELETE` | `/api/phone/auth/users` / `/api/phone/auth/users/{id}` | Lista ou remove usuários RBAC (Nível 5) |
| `GET` | `/api/phone/auth/audit` | Consulta o log local sanitizado de auditoria (Nível 5) |
| `GET` | `/api/phone/brief` | Resumo do dia com métricas do PC e contagens |
| `GET` | `/api/phone/tasks` | Lista tarefas recentes em segundo plano |
| `WS` | `/ws` | Canal em tempo real (aceita `token` ou `phone_key`) |

---

## Estrutura do Projeto

```text
├── main.py                  # Ponto de entrada e loop de sessão de voz
├── ui.py                    # Fachada thread-safe da interface Qt
├── actions/                 # Ações e ferramentas executadas em worker threads
├── agents/                  # Perfis dos agentes especialistas (*.md)
├── android_app/             # Projeto Android e APK assinado (Jarvis)
├── core/                    # Motores de voz, visão, segurança, idiomas, tarefas e túnel móvel
├── dashboard/               # Servidor FastAPI/WebSocket, auth e aplicativo móvel (PWA)
├── gui/                     # Interface desktop PyQt6, Face/Reator 3D e painéis
├── integrations/meowcaller/ # Sidecar em Go para integração com WhatsApp
├── locales/                 # Catálogos de strings e nomes de idiomas (CLDR)
├── memory/                  # Configuração criptografada e memórias locais
├── models/                  # Modelos locais de visão (face/mãos)
├── plugins/                 # Pasta para plugins drop-in
├── providers/               # Provedores intercambiáveis de LLM, STT e TTS
└── tools/                   # Scripts auxiliares e testes manuais
```

---

## Qualidade, Testes e CI

A configuração de `pytest` e `ruff` está em `pyproject.toml`, e o pipeline de CI em `.github/workflows/ci.yml` executa lint, verificação de compilação (`compileall`), testes Python (com Qt headless) e testes Go (`integrations/meowcaller`).

```bash
ruff check .
python -m compileall -q actions core dashboard gui memory providers tools main.py ui.py setup.py
QT_QPA_PLATFORM=offscreen pytest -q
(cd integrations/meowcaller && go test ./...)
```

Consulte [REFACTORING.md](REFACTORING.md) para o roadmap incremental de modularização dos maiores arquivos e [AGENTS.md](AGENTS.md) para as diretrizes técnicas de contribuição.

---

## Licença

Distribuído sob a licença **Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)**. Consulte o arquivo [LICENSE](LICENSE) para detalhes.
