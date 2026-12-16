# MeetingRec Studio

Gravador nativo de reuniões e notas rápidas para **Linux (PipeWire)** com **transcrição local multilíngue** (`faster-whisper` em CPU INT8), **separação automática de canais (`Você` vs `Participantes`)**, ícone persistente na bandeja (`systemd --user`) e interface visual em **GTK 3**.

Feito para quem precisa gravar reuniões (Meet, Teams, Zoom, etc.) ou anotações pessoais em áudio **sem bot na chamada**, **sem precisar selecionar dispositivos toda hora** e **sem precisar de GPU dedicada**.

---

## Principais recursos

- **Zero seleção manual de dispositivos:** acompanha automaticamente o microfone padrão (`@DEFAULT_AUDIO_SOURCE@`) e o monitor da saída padrão (`stream.capture.sink=true`) no PipeWire/WirePlumber — mesmo trocando entre fone Bluetooth, microfone USB e alto-falantes internos no meio da reunião.
- **Dois modos de gravação:**
  - **Reunião (`Ctrl+Alt+R`):** captura em **estéreo discreto** (`-joint_stereo 0` no MP3, ou Opus/FLAC), colocando **seu microfone no Canal Esquerdo (`Você`)** e o **áudio da reunião no Canal Direito (`Participantes`)**, sem vazamento entre canais.
  - **Nota Rápida (`Ctrl+Alt+N`):** captura **somente o microfone** (ignora música/vídeos nos fones), gera texto corrido limpo e copia automaticamente para o clipboard.
- **Transcrição local automática e multilíngue:**
  - Usa `faster-whisper` (`CTranslate2` INT8 em CPU + Silero VAD + `multilingual=True`), detectando automaticamente idiomas como **Português, Inglês, Espanhol e Italiano** (inclusive em reuniões bilíngues).
  - Pula automaticamente canais silenciosos (sem alucinações) e mescla `[Você]` e `[Participantes]` em ordem cronológica em arquivos `.md` e `.txt` dentro de `~/Downloads/Transcripts/`.
- **Interface Visual GTK 3 (`meeting-rec-ui`):**
  - Botões rápidos de Reunião e Nota Rápida, campo de título e cronômetro ao vivo.
  - **VU Meters em tempo real** separados para Microfone e Saída.
  - Biblioteca de `~/Downloads/Transcripts` com busca por nome e no conteúdo das transcrições e resumos, visualizador em abas, atalhos de cópia e ações para ouvir, retranscrever, renomear e apagar arquivos.
  - **Resumos com templates editáveis** em português do Brasil e, para reuniões em outros idiomas, também nos idiomas originais. Exportação PDF com tabelas de ações e numeração de páginas.
  - **Google Drive** com seletor de pastas e sincronização incremental de arquivos locais.
  - **Importação de áudios Plaud Note Pro por Bluetooth LE**, escolha de gravações e fila de transcrição. Também aceita arquivos de uma pasta local.
- **Ícone permanente na bandeja (`systemd --user`):**
  - Mostra o cronômetro `REC MM:SS`, transcrição, geração de resumo ou sincronização com o Drive, além dos dispositivos PipeWire ativos.

---

## Requisitos (Ubuntu 24.04 / Debian)

A instalação do **MeetingRec Studio** não precisa de `sudo`, mas espera os pacotes padrão de áudio/GTK do sistema:

```bash
sudo apt update && sudo apt install -y \
  pipewire-bin wireplumber pulseaudio-utils ffmpeg \
  python3-venv python3-gi gir1.2-gtk-3.0 \
  gir1.2-ayatanaappindicator3-0.1 libnotify-bin zenity xclip \
  libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core
```

---

## Instalação rápida

```bash
git clone https://github.com/jeanmartina/meeting-rec-studio.git
cd meeting-rec-studio
./install.sh
```

### Opções do instalador

| Flag | O que faz |
|---|---|
| `--symlink` | Instala via symlinks apontando para o repositório (ideal para desenvolvimento local) |
| `--no-venv` | Pula a criação/atualização da virtualenv `faster-whisper` |
| `--upgrade-venv` | Atualiza os pacotes Python dentro de `~/.local/share/meeting-rec/venv` |
| `--no-shortcuts` | Não altera atalhos globais do MATE |
| `--no-start` | Instala sem iniciar o serviço da bandeja |
| `--check-only` | Apenas verifica se todas as dependências de sistema estão presentes |

Na primeira transcrição, o modelo selecionado (`large-v3-turbo` por padrão; `medium` e `small` também disponíveis nas preferências) é baixado automaticamente para o cache local do Hugging Face (`~/.cache/huggingface/`).

---

## Como usar

- **Atalhos globais (MATE configurado automaticamente):**
  - `Ctrl+Alt+R` — inicia/para gravação de **Reunião** (Mic + Sistema)
  - `Ctrl+Alt+N` — inicia/para **Nota Rápida** (somente Mic)
- **Painel visual:** clique no ícone de microfone na barra do sistema → **Abrir Painel Visual**, ou abra **MeetingRec Studio** no menu de aplicativos, ou execute `meeting-rec-ui`.
- **CLI:**
  ```bash
  meeting-rec start [--name "Reuniao_Projeto"] [--format mp3|ogg|flac]
  meeting-rec start --mic-only [--name "Nota_Ideia"]
  meeting-rec stop
  meeting-rec toggle
  meeting-rec note-toggle
  meeting-rec status [--json]
  meeting-rec transcribe /caminho/para/audio.mp3
  meeting-rec devices
  meeting-rec summarize /caminho/reuniao.md --provider codex --model gpt-6.2-sol --effort high
  meeting-rec export-pdf /caminho/reuniao.summary.md --section all
  meeting-rec sync
  meeting-rec plaud-ble-scan
  meeting-rec plaud-ble-inspect AA:BB:CC:DD:EE:FF
  meeting-rec plaud-ble-list --address AA:BB:CC:DD:EE:FF
  meeting-rec plaud-ble-pull --address AA:BB:CC:DD:EE:FF --ids ID --transcribe --summarize
  meeting-rec plaud-scan --path /caminho/dos/audios
  meeting-rec plaud-import --path /caminho/dos/audios --all --transcribe --summarize
  ```

---

## Resumos e templates de IA

1. Instale o **Codex CLI** ou o **Claude Code**. Em **Preferências → IA & Templates**, selecione o provedor e clique em **🔑 Autenticar CLI** para entrar no terminal. Para o Codex aberto pelo menu do MATE, o botão usa a sessão de `env -u CODEX_HOME codex login`.
2. Use **Modelo** para escolher ou digitar o identificador e **Esforço** para selecionar uma opção separada. Os campos vazios usam o padrão do CLI. O CLI usa a sessão autenticada e envia o texto ao provedor, de acordo com os limites da conta. Se o comando falhar, o Studio mostra a razão e registra os diagnósticos em `~/.local/state/meeting-rec/meeting-rec.log`.
3. Abra **Editar templates…** para criar, duplicar e editar. As alterações nos cinco templates incluídos ficam no diretório de estado do usuário. **Remover / Restaurar** exclui um template criado pelo usuário ou restaura a versão incluída.
4. O Studio gera resumos automaticamente depois de transcrever fala quando a opção estiver ativa. Use **✨ Resumo → ⚡ Gerar / Regerar** para escolher outro template ou repetir a geração. Transcrições longas são condensadas em trechos antes da geração final.

## Exportar PDF

Na aba **✨ Resumo**, clique em **📄 Gerar PDF**. Para um resumo bilíngue, escolha **Português**, **Idioma Original** ou **Ambos**. O Studio grava `<nome>.summary.pdf` ao lado da transcrição e oferece abrir o PDF ou salvar uma cópia. Na CLI, use `--section pt|original|all` e `--output /caminho/arquivo.pdf` para escolher outra saída.

## Configurar o Google Drive

1. Crie ou selecione um projeto no **Google Cloud Console** e ative a **Google Drive API**.
2. Em **Google Auth Platform → Branding**, configure o nome do app e o e-mail de suporte. Em **Público-alvo / Audience**, use **Externo → Teste** e inclua seu próprio e-mail em **Usuários de teste**.
3. Em **Acesso a dados / Data Access**, adicione o escopo `https://www.googleapis.com/auth/drive`. Esse acesso permite navegar nas pastas existentes e atualizar os arquivos enviados.
4. Em **Clientes / Clients**, crie um cliente OAuth do tipo **Aplicativo para computador** e baixe o JSON. [Guia oficial da API Google Drive](https://developers.google.com/workspace/drive/api/quickstart/python).
5. No Studio, em **Preferências → Google Drive**, clique em **Importar JSON…** e **Conectar**. Autorize a conta no navegador e volte ao Studio.
6. Clique em **Escolher pasta…**. Abra subpastas com clique duplo, filtre pelo nome ou use **Nova pasta…**. Clique em **Usar esta pasta** para ativar a sincronização.

Use **🔄 Sincronizar** para enviar a biblioteca e conferir o indicador por gravação. Por padrão, a sincronização automática inclui transcrições, resumos Markdown e PDFs. Marque **Sincronizar também os áudios** para incluir as gravações. Arquivos alterados são atualizados pelo ID remoto. Exclusões locais preservam a cópia no Drive.

O JSON do cliente fica com permissão `0600` no diretório de estado. O token fica no chaveiro do sistema, com fallback para arquivo `0600` quando o chaveiro estiver indisponível. No modo de teste externo, a autorização expira após sete dias. Clique em **Conectar** para renová-la. [Documentação de público-alvo do Google](https://support.google.com/cloud/answer/15549945).

## Importar de um Plaud

1. Pressione o botão do Note Pro para acordá-lo e feche ou desconecte o aplicativo Plaud no celular. No Studio, abra **📥 Plaud → 🔍 Buscar Plaud Note Pro (Bluetooth)**. Selecione o aparelho e use **Inspecionar GATT** para consultar os serviços, o firmware e a bateria que ele expõe. É possível salvar o MAC como aparelho padrão.
2. Para listar e baixar pelo protocolo 20, use **Importar credenciais locais…**. Selecione um JSON do vínculo existente com `serial`, `bindingToken`, `signature` (Base64) e `privateKey` (RSA de 2048 bits em PEM). Também é possível selecionar um diretório com `sn_signature.json` e `user_rsa_private.pem` e informar o número de série e o `bindingToken` do mesmo vínculo. O Studio valida os dados e grava as credenciais com permissão `0600` em `~/.local/state/meeting-rec/plaud_keys/`.
3. Clique em **Listar gravações**, marque os itens e selecione **Baixar selecionadas**. O Studio autentica a conexão BLE usando as chaves já existentes, grava o áudio em Ogg/Opus e mantém os originais no Plaud. As opções de transcrição, resumo e sincronização com seu Google Drive seguem as preferências escolhidas.

O fluxo de transferência funciona diretamente por Bluetooth. A importação depende das credenciais de um vínculo existente com o gravador. O provisionamento inicial de chaves Plaud e a transferência pelo protocolo 30 ficam fora do fluxo atual. O Note Pro usa USB para carregar. [Referência do protocolo do Note Pro](https://github.com/roopen219/plaude-archiver/blob/main/PLAUD_NOTE_PRO_PROTOCOL.md).

Para áudios já disponíveis no computador, use **Importar de pasta local…**. O importador aceita MP3, WAV, Opus, M4A, Ogg, FLAC e AAC.

---

## Onde os arquivos ficam

| Caminho | Conteúdo |
|---|---|
| `~/Downloads/Transcripts/` | Áudios gravados ou importados, transcrições, resumos `.summary.md` e PDFs `.summary.pdf` |
| `~/.local/bin/meeting-rec{,-tray,-ui}` | Executáveis da CLI, bandeja e janela GTK 3 |
| `~/.local/share/meeting-rec/` | Módulos Python e virtualenv isolada `venv/` |
| `~/.local/state/meeting-rec/` | `config.json`, histórico (`history.jsonl`) e logs (`meeting-rec.log`) |
| `~/.local/state/meeting-rec/templates/` | Templates personalizados e alterações nos templates incluídos |
| `~/.local/state/meeting-rec/` | Credenciais OAuth, manifesto de sincronização e histórico de importações Plaud |
| `~/.config/systemd/user/meeting-rec-tray.service` | Serviço persistente do ícone na bandeja |

---

## Desinstalação

```bash
./uninstall.sh                 # remove binários, serviço e atalhos de menu (preserva venv e config)
./uninstall.sh --purge-venv    # remove também a virtualenv do faster-whisper
./uninstall.sh --purge-config  # remove também configurações e logs
```

Suas gravações e transcrições em `~/Downloads/Transcripts/` **nunca** são apagadas pelo desinstalador.

## Licença

[MIT](LICENSE)
