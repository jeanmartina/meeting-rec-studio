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
  - Biblioteca de `~/Downloads/Transcripts` com busca instantânea em títulos e conteúdo, visualizador colorido, copiar texto (1 clique), ouvir áudio, retranscrever, renomear em conjunto (`.mp3`/`.md`/`.txt`) e **apagar só o áudio** mantendo os textos.
- **Ícone permanente na bandeja (`systemd --user`):**
  - Mostra status pronto, cronômetro `REC MM:SS` ou `Transcrevendo...`, além dos dispositivos PipeWire ativos e preferências sincronizadas.

---

## Requisitos (Ubuntu 24.04 / Debian)

A instalação do **MeetingRec Studio** não precisa de `sudo`, mas espera os pacotes padrão de áudio/GTK do sistema:

```bash
sudo apt update && sudo apt install -y \
  pipewire-bin wireplumber pulseaudio-utils ffmpeg \
  python3-venv python3-gi gir1.2-gtk-3.0 \
  gir1.2-ayatanaappindicator3-0.1 libnotify-bin zenity xclip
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
  ```

---

## Onde os arquivos ficam

| Caminho | Conteúdo |
|---|---|
| `~/Downloads/Transcripts/` | Áudios gravados e transcrições (`.md` e `.txt`) |
| `~/.local/bin/meeting-rec{,-tray,-ui}` | Executáveis da CLI, bandeja e janela GTK 3 |
| `~/.local/share/meeting-rec/` | Módulos Python e virtualenv isolada `venv/` |
| `~/.local/state/meeting-rec/` | `config.json`, histórico (`history.jsonl`) e logs (`meeting-rec.log`) |
| `~/.config/systemd/user/meeting-rec-tray.service` | Serviço persistente do ícone na bandeja |

---

## Desinstalação

```bash
./uninstall.sh                 # remove binários, serviço e atalhos (preserva venv e config)
./uninstall.sh --purge-venv    # remove também a virtualenv do faster-whisper
./uninstall.sh --purge-config  # remove também configurações e logs
```

Suas gravações e transcrições em `~/Downloads/Transcripts/` **nunca** são apagadas pelo desinstalador.

## Licença

[MIT](LICENSE)
