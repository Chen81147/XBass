# XBass

> Local audio → bass tab → Guitar Pro 7. Everything runs on your machine; nothing is uploaded to the cloud.

XBass is a local-first audio-to-bass-tab tool: it uses Dettato to transcribe the bass, Beat This! to detect tempo, converts MIDI to alphaTex, and renders, edits, and exports Guitar Pro 7 tabs in the browser. No account is required, and your audio never leaves your machine.

[中文](README.md) | [English](README.en.md)

![Overview](docs/ui-overview.png)

| Progress | Job log |
|---|---|
| ![Progress](docs/ui-progress.png) | ![Job log](docs/ui-log.png) |

| Editor | Trash and restore |
|---|---|
| ![Editor](docs/ui-editor.png) | ![Trash](docs/ui-trash.png) |

## Features

- **Local processing**: after upload, Demucs + Dettato run in the background; audio is never uploaded
- **Separate, then transcribe**: split the mix into drums/bass/vocals/other, transcribe only the bass stem, and preview each stem on the result page
- **Existing bass stem**: if you already separated the track with Demucs/UVR/Moises, upload the bass stem directly and skip separation (BPM can only be detected from the bass stem; the UI warns that accuracy may drop)
- **Two-step flow**: choosing a file only prepares the job; processing starts after you confirm the key and click "Start transcription"
- **Five-stage progress bar**: separation → transcription → BPM detection → fingering/tab conversion → GP generation, with per-stage timing and status, plus global/job logs and trash recovery
- **Long-audio protection**: automatic chunking based on available memory, overlapping merge, MPS cache cleanup, and a memory watchdog
- **Key**: automatic original-key detection (major/minor); transpose across 12 major and 12 minor keys
- **Browser editing and playback**: standard notation + tab switch, click a note to change string/fret, undo, play from that note; Logic Pro-style transport, cursor following, 0.5–2x speed
- **Export**: GP7 and PDF; edited `.gp` files are saved back into the project directory
- **MCP integration**: use the standalone `xbass-mcp` server to let AI clients (WorkBuddy, Claude, etc.) call the local XBass transcriber

## Pipeline

```text
audio
  → Demucs (separation: drums / bass / vocals / other, htdemucs by default)
  → bass.wav
  → Dettato (transcribes only the bass stem, skipping grouper/drums, auto-chunks long audio)
  → MIDI
  → Beat This! (detects BPM from the original mix, not the bass stem)
     · uploading an existing bass stem skips separation; BPM can only be detected from the bass stem
  → scripts/midi_to_alphatex.py (beat/bar alignment + cross-bar ties + DP fingering + key transposition)
  → alphaTex
  → alphaTab (Node) → .gp (GP7)
  → alphaTab rendering / editing / playback / export in the browser
```

Separation (`scripts/separate_worker.py`):

- Runs Demucs inference once; `bass.wav` goes to Dettato, while the other three stems are compressed to 192 kbps MP3 for preview
- Always uses `htdemucs` (the old `htdemucs_ft` was about 11x slower with little benefit and has been removed)
- Automatically falls back to CPU if MPS fails; if separation fails entirely, `XBASS_SEPARATE_FALLBACK` controls whether to transcribe the full mix, and the result page shows a warning

Transcription (`scripts/dettato_worker.py`):

- 30-second chunks on 16GB machines, 60 seconds on 24GB, 90 seconds on 32GB+; adjacent chunks overlap by 4–12 seconds and are deduplicated by pitch/onset before merging
- Aborts the job when `XBASS_MAX_WORKER_MB` is exceeded to protect the machine

## Quick start

### Requirements

- macOS (Apple Silicon recommended; MPS is used automatically) or Linux
- Python 3.11, Node.js 22+, and [uv](https://docs.astral.sh/uv/)
- `ffmpeg` (required for m4a/aac; optional for mp3/wav/flac)
- Guitar Pro 8 or any alphaTab-compatible `.gp` viewer (optional)

### Installation

`vendor/` is not committed by default; fetch the third-party source first (see `vendor/README.md` for the pinned commit):

```bash
mkdir -p vendor
git clone https://github.com/kobimusic/dettato vendor/dettato

scripts/setup.sh
cp .env.example .env
```

`setup.sh` creates the root `.venv` and `app/backend/.venv` and installs Dettato, backend, and frontend dependencies. The first run downloads model weights; `.env.example` contains mirror settings.

### Start

For daily use, app mode is recommended (only one port). Use dev mode when changing the frontend:

```bash
# Dev mode: backend + Vite in one command, ports resolved automatically
.venv/bin/python scripts/dev.py

# Inspect port usage / stop / force restart
.venv/bin/python scripts/dev.py --status
.venv/bin/python scripts/dev.py --stop
.venv/bin/python scripts/dev.py --restart
# Open http://localhost:5173
```

- The backend picks an unused port from 8000/8001/8002 (when a packaged build occupies 8000, it uses 8001) and tells Vite where to proxy through `XBASS_API`, so Vite will no longer accidentally connect to the packaged app;
- Both PIDs are recorded in `.cache/xbass-dev/server.json`; logs are in `.cache/xbass-dev/*.log`;
- `--status` is read-only and shows whether each port belongs to this checkout or another installation;
- You can also use two terminals; Vite's `/api` still points to `127.0.0.1:8000` by default:

```bash
# Terminal 1
cd app/backend && .venv/bin/uvicorn main:app --reload --port 8000
# Terminal 2 (point XBASS_API at the backend if it is not on 8000)
cd app/web && XBASS_API=http://127.0.0.1:8001 npm run dev
```

### App mode (standalone window, no address bar)

After building the frontend once, the backend serves `app/web/dist` directly. One command starts it and opens a standalone window:

```bash
cd app/web && npm run build && cd ../..
.venv/bin/python scripts/launch_app.py
```

- Automatically picks a free port (8000 → 8001 → 8002) and opens the window after `/api/health` is ready;
- Prefers Chrome / Edge / Chromium `--app` mode, falling back to the default browser;
- Reuses a backend of the same version; if an older version in the same directory is detected, it stops it first to avoid opening a stale UI;
- Closing the window does not stop the background service; use `--stop` to stop it (refuses while jobs are running);
- `--dry-run` only prints the commands that would run; `--stop` locates this installation's backend by port, so it still works if the state file is lost (refuses while jobs are running; use `--force` to override).

After building `dist`, you can also visit `http://127.0.0.1:8000/` directly. For development, keep using `scripts/dev.py` (Vite `:5173` + `/api` proxying to the actual backend port).

Port convention: production use occupies exactly **one** port; only dev mode adds Vite `:5173` (for hot reload), managed by `scripts/dev.py`.

To distribute builds to yourself or others (macOS arm64 / Windows x64), see [`docs/PACKAGING.md`](docs/PACKAGING.md). The default is a **slim** package: on first launch, the web UI downloads the inference engine, models, Node, and ffmpeg, then works offline:

```bash
# Gitee release: 36–69MB per artifact
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg
.venv/bin/python scripts/release.py --target win-x64 --formats zip

# Full offline package (no component downloads, large; store externally)
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

See [`docs/releases/V1.0.3.md`](docs/releases/V1.0.3.md) for the current release notes and verification record.

You can also run the full CLI pipeline:

```bash
scripts/poc_dettato.sh data/input/your-song.wav
# -> data/output/your-song.alphatex
# -> data/output/your-song.gp
```

## Usage

### Browser

1. Open `http://localhost:5173`, then drag in or choose audio (mp3 / wav / flac / m4a / aac / ogg / aiff)
2. Choose a key on the right side of the progress panel (default: "Original key (auto-detect)") and click "Start transcription"
3. Wait for the pipeline to finish; expand "Job log" if you need to troubleshoot
4. Click a note in the score, change string/fret on the right side of the progress panel, and apply; song title and artist can be edited under "Score info"
5. Use the "Export" menu to download `.gp` or `.pdf`; edited versions are also saved back to `data/output/projects/<jobId>/bass.edited.gp`
6. Jobs can be deleted on hover or dragged into the trash (logical delete); restore from the trash dialog, while "Empty trash" permanently deletes them

### API

```bash
# Upload and create a job (automatic separation)
curl -F "file=@data/input/your-song.wav" http://127.0.0.1:8000/api/transcribe
# -> {"jobId":"your-song.wav"} (project folder name, derived from the uploaded filename)

# Poll job status
curl http://127.0.0.1:8000/api/jobs/your-song.wav
```

Main endpoints:

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/transcribe` | Upload audio and create a job (automatic separation); optional form fields `title` / `artist` / `source_url` |
| `POST` | `/api/transcribe/bass` | Upload a pre-separated bass stem, skipping Demucs; also supports `title` / `artist` / `source_url` |
| `GET` | `/api/jobs` | Recent jobs (excludes trash) |
| `GET` | `/api/jobs/{id}` | Job status, stage, progress, ETA |
| `GET` | `/api/jobs/{id}/log` | Job log (`tail` adjustable) |
| `POST` | `/api/jobs/{id}/cancel` | Cancel a queued/running job (final state `cancelled`) |
| `POST` | `/api/projects/{id}/trash` | Logical delete: move to trash, keep files |
| `POST` | `/api/projects/{id}/restore` | Restore a job from trash |
| `GET` | `/api/trash` | Trash list |
| `DELETE` | `/api/trash` | Empty trash: permanently delete all projects |
| `GET` | `/api/projects/{id}/gp` | Download GP7 (edited version preferred) |
| `PUT` | `/api/projects/{id}/gp` | Save a GP7 edited in the browser |
| `GET` | `/api/projects/{id}/alphatex` | alphaTex text |
| `GET` | `/api/projects/{id}/midi` | MIDI |
| `DELETE` | `/api/projects/{id}` | Permanently delete a single job (not while running) |
| `GET` | `/api/setup/status` | First-launch component status / available profiles |
| `POST` | `/api/setup/start` | Start downloading and installing components (`?profile=cpu|cuda|mps`) |
| `POST` | `/api/setup/cancel` | Cancel the current installation |
| `GET` | `/api/setup/log` | Component installation log |
| `GET` | `/health` | Health check, device, memory limit |

### MCP (AI client integration)

[MCP (Model Context Protocol)](https://modelcontextprotocol.io) is a protocol that lets AI clients call external tools. [`xbass-mcp`](https://gitee.com/kevin95/xbass-mcp) is a standalone Node.js MCP server that connects AI clients to the local XBass backend: the AI client obtains the audio itself, hands the local file to XBass for transcription, and then retrieves GP / alphaTex / MIDI through tools. It only calls the local backend over HTTP; it does not duplicate the pipeline, does not need a Python environment, and audio is still processed locally without cloud upload.

> Start XBass first (desktop app or dev server), and prepare Node.js ≥ 18.17 and Git. It is currently released only on Gitee and not yet on npm; do not use `npx xbass-mcp`.

Quick install:

```bash
git clone https://gitee.com/kevin95/xbass-mcp.git
cd xbass-mcp
npm install
npm run build

node dist/index.js doctor   # check whether the XBass backend is reachable
node dist/index.js init     # print an MCP client config snippet
```

`init` prints JSON similar to the following (using the absolute path to your Node binary and the built `dist/index.js`; when a running XBass is detected, `XBASS_API` is included automatically):

```json
{
  "mcpServers": {
    "xbass": {
      "command": "/usr/local/bin/node",
      "args": ["/path/to/xbass-mcp/dist/index.js"],
      "env": { "XBASS_API": "http://127.0.0.1:8000" }
    }
  }
}
```

Merge the JSON into your AI client's MCP configuration (for WorkBuddy, `~/.workbuddy/mcp.json`; on Windows, `%USERPROFILE%\.workbuddy\mcp.json`; Claude and other clients use their own config locations), then restart or refresh the client and enable the `xbass` server. If `XBASS_API` is omitted, `xbass-mcp` reads the launcher state file and tries common ports automatically; if the backend uses a different port, set it manually (`XBASS_API=http://127.0.0.1:<port>`).

MCP provides these tools: `xbass_transcribe` (submit a local file), `xbass_wait` (wait for completion), `xbass_artifacts` (GP / alphaTex / MIDI paths and quality info), `xbass_job` / `xbass_log` / `xbass_cancel` / `xbass_projects`, and `xbass_doctor`. The typical flow is `xbass_transcribe → xbass_wait → xbass_artifacts`. `xbass_artifacts` returns `quality` (`ok` / `low` / `empty` / `unknown`) and `warnings`; an empty tab usually means the wrong audio version was used, so ask the AI to show you these warnings first. See the [xbass-mcp README](https://gitee.com/kevin95/xbass-mcp#tools) for the full tool reference.

## Configuration

| Environment variable | Default | Description |
|---|---|---|
| `HF_ENDPOINT` | `https://hf-mirror.com` | Hugging Face mirror |
| `HF_HOME` | `./.cache/huggingface` | Model cache directory |
| `HF_HUB_OFFLINE` | automatic | Set to `1` automatically when all weights are cached, skipping network checks |
| `XBASS_DEVICE` | macOS `mps`, otherwise `cpu` | Force `cpu` for stability, but much slower |
| `XBASS_CHUNK_SECONDS` | automatic by memory | Chunk length, 30/60/90 seconds by default; smaller uses less memory but is slower |
| `XBASS_MAX_WORKER_MB` | half of memory, max 12288 | Worker memory watchdog |
| `XBASS_JOB_TIMEOUT` | `7200` | Per-job timeout (seconds) |
| `XBASS_MAX_UPLOAD_MB` | `100` | Maximum upload size per file; exceeded requests return 413 |
| `XBASS_BEAT_CHECKPOINT` | auto-download | Beat This! local checkpoint path |
| `XBASS_SEPARATE` | `1` | Whether API calls without an explicit `separate` should separate first; web uploads always separate |
| `XBASS_SEPARATOR_MODEL` | `htdemucs` | Only `htdemucs` (`htdemucs_ft` removed) |
| `XBASS_SEPARATOR_DEVICE` | same as `XBASS_DEVICE` | Separation device; falls back to CPU if MPS fails |
| `XBASS_SEPARATOR_OVERLAP` | `0.25` | Demucs chunk overlap; smaller is faster |
| `XBASS_SEPARATOR_SHIFTS` | `1` | Demucs shift averaging count; >1 is slower but more stable |
| `XBASS_SEPARATE_FALLBACK` | `1` | Fall back to transcribing the full mix if separation fails |
| `XBASS_SEPARATE_TIMEOUT` | `1800` | Separation timeout (seconds) |
| `XBASS_HOME` | unset | Enables packaged mode; components/models/projects live in this directory |
| `XBASS_COMPONENT_PROFILE` | automatic | Force `mps` / `cpu` / `cuda` for first-time installation |
| `XBASS_PIP_INDEX` | USTC PyPI | Python mirror for component installation (defaults to Tsinghua/Huawei/Tencent/Aliyun/pypi.org) |
| `XBASS_NODE` / `XBASS_FFMPEG` | `XBASS_HOME/bin` | Override paths to the downloaded Node / ffmpeg |

## Project structure

```text
xbass/
├── app/
│   ├── backend/            FastAPI + Python 3.11
│   │   └── main.py         jobs, progress, logs, trash, memory watchdog
│   └── web/                Vite + React + alphaTab
│       ├── src/App.tsx
│       ├── src/Setup.tsx    first-launch component installer
│       ├── src/styles.css
│       └── public/         favicon + alphaTab-generated assets (font/soundfont not committed)
├── scripts/
│   ├── separate_worker.py  Demucs separation + real progress events
│   ├── dettato_worker.py   safe chunked transcription + real progress events
│   ├── components.py       first-launch component manifest / download / verification
│   ├── release.py          slim / offline release builds
│   ├── detect_tempo.py     Beat This! BPM detection
│   ├── midi_to_alphatex.py MIDI → alphaTex + fingering + transposition
│   ├── poc_dettato.sh      full CLI pipeline
│   └── logs/               local logs (not committed)
├── data/
│   ├── input/              uploaded audio (not committed)
│   └── output/             artifacts and job.json/job.log (not committed)
├── docs/                   design, POC, screenshots
├── vendor/                 third-party source (not committed)
├── AGENTS.md               repository notes for future coding sessions
├── LICENSE                 MIT
├── .env.example
└── README.md
```

## Development and testing

```bash
# Frontend type check / build
cd app/web && npm run typecheck && npm run build

# Backend and script syntax checks
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/dettato_worker.py scripts/midi_to_alphatex.py scripts/detect_tempo.py
```

E2E requires both frontend and backend to be running and local test media:

```bash
cd app/web && node scripts/e2e.mjs                        # upload 30s audio → wait for completion → check rendering
cd app/web && E2E_PROJECT=<project folder> node scripts/editor-e2e.mjs  # load finished job → change fret → undo → export
```

- `e2e.mjs` reads `data/input/norwegian-wood-30s.wav` by default; override with `E2E_AUDIO`
- `editor-e2e.mjs` uses completed project `05482624` by default; override with `E2E_PROJECT`
- The Chrome path in the scripts is the macOS default; change the `CHROME` constant on other platforms
- Pure frontend style/layout changes only need `typecheck + build`; run E2E only for transcription, playback, alphaTab, file APIs, or job-flow changes

## Known limitations

1. BPM is detected locally by Beat This!; weak rhythms, tempo changes, or drumless songs may be inaccurate, and the existing-bass-stem mode often detects double tempo
2. Fingering is a DP approximation (low-position preference + fewer position shifts), not optimal performance fingering; only 4/4 and a 16th-note grid are handled, triplets/swing are not
3. Only GP7 is exported; GP5 is not supported
4. Long-audio chunking and separation fallback may introduce boundary differences or extra harmonics; each project uses about 70 MB (bass.wav + three MP3 stems)
5. The browser does not yet support drag-to-loop or waveform synchronization

## License and acknowledgements

This project is licensed under the **MIT License**; see the root `LICENSE`. Third-party components follow their respective licenses:

- Dettato: **Apache-2.0 (code + weights)**, commercial use allowed
- Demucs: code MIT; check the weight and training-data terms before commercial use
- alphaTab: MPL-2.0
- Beat This! and model weights: follow upstream licenses
- Bravura font: SIL OFL; see the LICENSE in the generated soundfont directory

Thanks to [kobimusic/dettato](https://github.com/kobimusic/dettato),
[Demucs](https://github.com/facebookresearch/demucs),
[alphaTab](https://www.alphatab.net/),
[Guitar Pro](https://www.guitar-pro.com/), and all open-source audio transcription projects.

> The repository does not include copyrighted audio; `data/input/` and `data/output/` are ignored by default. Only process audio you have the rights to use.
