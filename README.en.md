# XDrumer

> Local audio → drum score → Guitar Pro 7 / PDF. Everything runs on your machine; nothing is uploaded to the cloud.

XDrumer is a local-first audio-to-drum-score tool: it isolates the drum stem with Demucs, detects drum hits with Dettato's drum model, detects BPM on the original mix with Beat This!, quantizes the hits into a publication-style two-voice drum score (alphaTex), and renders a read-only preview with playback in the browser. Export to Guitar Pro 7 (`.gp`) or PDF. No account is required, and your audio never leaves your machine.

[中文](README.md) | [English](README.en.md)

## Features

- **Local processing**: separation, drum transcription, tempo detection, and notation all run locally in the background; audio is never uploaded
- **Drum-score only**: one pipeline — separation → drum transcription → BPM detection → drum notation → GP export
- **Publication-style notation**: neutral-clef staff, 4/4, 16th-note grid; upper voice (hi-hat/crash/snare/toms/percussion) stems up, lower voice (kick/pedal hi-hat) stems down; simultaneous kit pieces as chords; independent durations and rests per voice with beat beaming; empty bars as whole-bar rests; four bars per system, bar numbers, title/artist/tempo. No dynamics, accents, ghost notes, or ornaments are inferred from model confidence
- **Hard failure on separation errors**: a drum score requires the isolated drum stem, so a failed separation aborts the job with a clear error instead of falling back to the full mix
- **Stem preview**: only the original mix and the drum stem are exposed, with volume/mute and score-follow
- **Read-only browser experience**: alphaTab rendering and playback, loop, 0.5–2x speed, metronome, count-in; song title/artist can be edited and saved with the GP; the drum score itself stays read-only
- **Export**: GP7 and A4 paginated PDF; edited metadata is saved back to `drums.edited.gp`
- **Long-audio protection**: memory-aware chunked transcription, overlap deduplication, MPS/CUDA cache cleanup, and a memory watchdog
- **Job management**: five-stage progress, job logs, cancellation, logical delete, and trash restore

## Pipeline

```text
audio
  → Demucs separation (only the drum stem is transcribed; htdemucs by default)
  → drums.wav (+ 192 kbps drums.mp3 and a hard-linked original for preview)
  → Dettato drum model (automatic chunking + boundary deduplication)
  → drums.mid
  → Beat This! (detects BPM / beats / downbeats on the original audio)
  → scripts/drum_midi_to_alphatex.py (16th quantization + beat alignment + two-voice score)
  → drums.alphatex
  → app/web/scripts/alphatex-to-gp7.mjs → drums.gp (GP7)
  → alphaTab read-only rendering / playback / GP or PDF export in the browser
```

Separation (`scripts/separate_worker.py`):

- Runs Demucs inference once and writes `stems/drums.wav` (16-bit stereo) plus `stems/drums.mp3` for preview
- Always uses `htdemucs`; falls back to CPU if MPS fails
- Separation failure never falls back to the full mix: the job fails with status `error` and a clear message

Drum transcription (`scripts/drum_worker.py`):

- 30-second chunks on 16GB machines, 60 seconds on 24GB, 90 seconds on 32GB+; adjacent chunks overlap by 4–12 seconds and are deduplicated by kit piece/onset before merging
- Aborts the job when `XDRUMER_MAX_WORKER_MB` is exceeded to protect the machine

Notation (`scripts/drum_midi_to_alphatex.py`):

- Quantizes hits to a 4/4 16th-note grid using Beat This!'s beats/downbeats
- GM 35/36 (kick) and 44 (pedal hi-hat) form the lower voice; everything else forms the upper voice
- Uses alphaTab's built-in default drum articulations; chords, dotted values, rests, and beaming come from alphaTex voice syntax. Dynamics are hidden and no extra articulation is inferred

## Quick start

### Requirements

- macOS (Apple Silicon recommended; MPS is used automatically), Linux, or Windows
- Python 3.11, Node.js 22+, and [uv](https://docs.astral.sh/uv/)
- `ffmpeg` (required for m4a/aac and similar containers; optional for mp3/wav/flac)
- Guitar Pro 8 or any alphaTab-compatible `.gp` viewer (optional)

### Installation

`vendor/` is not committed by default; fetch the third-party source first (see `vendor/README.md` for the pinned commit):

```bash
mkdir -p vendor
git clone https://github.com/kobimusic/dettato vendor/dettato

scripts/setup.sh
cp .env.example .env
```

`setup.sh` creates the root `.venv` and `app/backend/.venv`, then installs Dettato, Demucs, Beat This!, backend, and frontend dependencies. Weights are fetched from the model cache or network on first use; see `.env.example` for mirror settings.

### Start

For daily use, app mode is recommended (only one port). Use dev mode when changing the frontend:

```bash
# Dev mode: backend + Vite in one command, ports resolved automatically
.venv/bin/python scripts/dev.py

# Read-only port check / stop / restart
.venv/bin/python scripts/dev.py --status
.venv/bin/python scripts/dev.py --stop
.venv/bin/python scripts/dev.py --restart
# Open http://localhost:6173
```

- The backend picks an unused port from 9000/9001/9002 (separate from XBass's 8000 range) and tells Vite where to proxy through `XDRUMER_API`
- Both PIDs are recorded in `.cache/xdrumer-dev/server.json`; logs are in `.cache/xdrumer-dev/*.log`
- `--status` is read-only and shows whether each port belongs to this checkout or another installation
- You can also use two terminals; Vite's `/api` points to `127.0.0.1:9000` by default:

```bash
# Terminal 1
cd app/backend && .venv/bin/uvicorn main:app --reload --port 9000
# Terminal 2 (point XDRUMER_API at the backend if it is not on 9000)
cd app/web && XDRUMER_API=http://127.0.0.1:9000 npm run dev
```

### App mode (standalone window, no address bar)

After building the frontend once, the backend serves `app/web/dist` directly:

```bash
cd app/web && npm run build && cd ../..
.venv/bin/python scripts/launch_app.py
```

- Automatically picks a free port (9000 → 9001 → 9002) and opens the window after `/api/health` is ready
- Prefers Chrome / Edge / Chromium `--app` mode, falling back to the default browser
- Reuses a backend of the same version; stops an older version in the same directory first
- Closing the window does not stop the background service; use `--stop` to stop it (refuses while jobs are running)
- `--dry-run` only prints the commands that would run; `--stop` locates this installation's backend by port, so it still works if the state file is lost (refuses while jobs are running; use `--force` to override)

Port convention: the installed XBass uses the 8000–8002 range while XDrumer uses its own range (app and dev backends pick 9000–9002; dev mode adds Vite `:6173`), so the two never compete.

To distribute builds (macOS arm64 / Windows x64), see [`docs/PACKAGING.md`](docs/PACKAGING.md).
The default **slim** build downloads the inference engine, models, Node, and ffmpeg on first launch, then works offline:

```bash
# Gitee release: 36–69MB per artifact
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg
.venv/bin/python scripts/release.py --target win-x64 --formats zip

# Full offline package (large; store externally)
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

### Manual CLI steps

```bash
# 1. Separation (drums.wav + drums.mp3 + separation.json)
.venv/bin/python scripts/separate_worker.py data/input/song.wav --out data/output/kits --model htdemucs

# 2. Drum transcription (drums.mid + drums.json)
.venv/bin/python scripts/drum_worker.py data/output/kits/drums.wav --out data/output/drum_work --device mps

# 3. Tempo detection on the original mix (tempo.json)
.venv/bin/python scripts/detect_tempo.py data/input/song.wav -o data/output/tempo.json

# 4. Drum MIDI → publication-style alphaTex (optional --stats-json)
.venv/bin/python scripts/drum_midi_to_alphatex.py data/output/drum_work/drums.mid \
  -o data/output/drums.alphatex --title "Song" --artist "Artist" \
  --bpm 120 --tempo-json data/output/tempo.json --stats-json data/output/drums.stats.json

# 5. alphaTex → GP7 (from app/web)
cd app/web
npm run gp7 -- ../../data/output/drums.alphatex ../../data/output/drums.gp
```

## Usage

### Browser

1. Open `http://localhost:6173`, then drag in or choose audio (mp3 / wav / flac / m4a / aac / ogg / aiff / webm, etc.)
2. Click "开始转谱" (start) and wait for the five stages; expand "任务日志" (job log) if you need to troubleshoot
3. When finished, edit song title/artist under "乐谱信息" (score info), or adjust stem preview and score-follow under "设置" (settings)
4. The transport supports play/pause, loop, speed (0.5/0.75/1/1.25/1.5/1.75/2), metronome, and count-in
5. Use the "导出" (export) menu to download `.gp` or `.pdf`; title/artist edits are saved with the edited GP to `data/output/projects/<jobId>/drums.edited.gp`
6. Jobs can be deleted on hover or dragged into the trash (logical delete); restore from the trash dialog, while "清空垃圾桶" (empty trash) permanently deletes them

The drum score is read-only: no string/fret editing or transposition. Old XBass projects are not compatible with this version.

### API

```bash
# Upload and create a job (automatic separation)
curl -F "file=@data/input/your-song.wav" http://127.0.0.1:9000/api/transcribe
# -> {"jobId":"your-song.wav"} (project folder name, derived from the uploaded filename)

# Poll job status
curl http://127.0.0.1:9000/api/jobs/your-song.wav
```

Main endpoints:

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/transcribe` | Upload audio and create a job; optional form fields `title` / `artist` / `source_url` |
| `GET` | `/api/jobs` | Recent jobs (excludes trash) |
| `GET` | `/api/jobs/{id}` | Job status, stage, progress, ETA, result summary |
| `GET` | `/api/jobs/{id}/log` | Job log (`tail` adjustable) |
| `POST` | `/api/jobs/{id}/cancel` | Cancel a queued/running job (final state `cancelled`) |
| `POST` | `/api/projects/{id}/trash` | Logical delete: move to trash, keep files |
| `POST` | `/api/projects/{id}/restore` | Restore a job from trash |
| `GET` | `/api/trash` | Trash list |
| `DELETE` | `/api/trash` | Empty trash: permanently delete all logically deleted projects |
| `GET` | `/api/projects/{id}/gp` | Download GP7 (`drums.edited.gp` preferred) |
| `PUT` | `/api/projects/{id}/gp` | Save a browser-edited GP7 (title/artist) |
| `GET` | `/api/projects/{id}/alphatex` | alphaTex text |
| `GET` | `/api/projects/{id}/midi` | Drum MIDI |
| `GET` | `/api/projects/{id}/stats` | Drum score stats (hits/bars/composition/dropped) |
| `PUT` | `/api/projects/{id}/meta` | Save song title / artist |
| `GET` | `/api/projects/{id}/stems` | Preview tracks (only `original` / `drums`) |
| `GET` | `/api/projects/{id}/stems/{name}` | Preview audio (supports Range) |
| `POST` | `/api/projects/{id}/reveal` | Open the stems folder in the OS file manager |
| `GET` | `/api/projects/{id}` | Project file list |
| `DELETE` | `/api/projects/{id}` | Permanently delete a single job (not while running) |
| `GET` | `/api/setup/status` | First-launch component status / available profiles |
| `POST` | `/api/setup/start` | Start downloading and installing components (`?profile=cpu|cuda|mps`) |
| `POST` | `/api/setup/cancel` | Cancel the current installation |
| `GET` | `/api/setup/log` | Component installation log |
| `GET` | `/api/health` | Health check, version, device, memory limit |

## Configuration

| Environment variable | Default | Description |
|---|---|---|
| `HF_ENDPOINT` | `https://hf-mirror.com` | Hugging Face mirror |
| `HF_HOME` | `./.cache/huggingface` | Model cache directory |
| `HF_HUB_OFFLINE` | automatic | Set to `1` automatically when all weights are cached |
| `XDRUMER_DEVICE` | macOS `mps`, otherwise `cpu` | Force `cpu` for stability, but much slower |
| `XDRUMER_DRUM_CHUNK_SECONDS` | automatic by memory | Drum transcription chunk length (30/60/90 seconds) |
| `XDRUMER_DRUM_CHUNK_OVERLAP_SECONDS` | automatic | Chunk overlap in seconds (4–12 by default) |
| `XDRUMER_MAX_WORKER_MB` | half of memory, max 12288 | Worker memory watchdog |
| `XDRUMER_JOB_TIMEOUT` | `7200` | Drum transcription / per-job timeout (seconds) |
| `XDRUMER_MAX_UPLOAD_MB` | `100` | Maximum upload size per file; exceeded requests return 413 |
| `XDRUMER_BEAT_CHECKPOINT` | auto-download | Beat This! local checkpoint path |
| `XDRUMER_BEAT_TIMEOUT` | `900` | Tempo detection timeout (seconds); falls back to a 120 BPM grid |
| `XDRUMER_SEPARATOR_MODEL` | `htdemucs` | Only `htdemucs` |
| `XDRUMER_SEPARATOR_DEVICE` | same as `XDRUMER_DEVICE` | Separation device; falls back to CPU if MPS fails |
| `XDRUMER_SEPARATOR_OVERLAP` | `0.25` | Demucs chunk overlap; smaller is faster |
| `XDRUMER_SEPARATOR_SHIFTS` | `1` | Demucs shift averaging count; >1 is slower but more stable |
| `XDRUMER_SEPARATE_TIMEOUT` | `1800` | Separation timeout (seconds) |
| `XDRUMER_HOME` | unset | Enables packaged mode; components/models/projects live in this directory |
| `XDRUMER_COMPONENT_PROFILE` | automatic | Force `mps` / `cpu` / `cuda` for first-time installation |
| `XDRUMER_PIP_INDEX` | USTC PyPI | Python mirror for component installation |
| `XDRUMER_NODE` / `XDRUMER_FFMPEG` | `XDRUMER_HOME/bin` | Override paths to the downloaded Node / ffmpeg |

## Project structure

```text
xbass/                        repository directory may keep the old name
├── app/
│   ├── backend/              FastAPI + Python 3.11
│   │   ├── main.py           jobs, progress, logs, trash, memory watchdog
│   │   └── pyproject.toml
│   └── web/                  Vite + React + alphaTab
│       ├── src/App.tsx       read-only drum score UI + __xdrumerApi test hook
│       ├── src/Setup.tsx     first-launch component installer
│       ├── src/StemMixer.tsx original/drums preview
│       ├── src/styles.css
│       └── public/           favicon + alphaTab-generated assets (font/soundfont not committed)
├── scripts/
│   ├── separate_worker.py    Demucs separation + real progress events
│   ├── drum_worker.py        Dettato drum model chunking + deduplication
│   ├── drum_midi_to_alphatex.py publication-style two-voice drum notation
│   ├── detect_tempo.py       Beat This! tempo detection on the original mix
│   ├── components.py         first-launch component manifest / download / verification
│   ├── release.py            slim / offline release builds
│   ├── launch_app.py         app-mode launcher
│   ├── dev.py                dev-mode launcher
│   └── logs/                 local logs (not committed)
├── data/
│   ├── input/                uploaded audio (not committed)
│   └── output/               artifacts and job.json/job.log (not committed)
├── docs/                     design, historical research, release notes
├── vendor/                   third-party source (not committed)
├── AGENTS.md                 repository notes for future coding sessions
├── LICENSE                   MIT
├── .env.example
└── README.md
```

## Job artifacts

Task directory: `data/output/projects/<jobId>/`

- `job.json` / `job.log`
- `stems/drums.wav`, `stems/drums.mp3`, `stems/original.<ext>`, `stems/separation.json`
- `tempo.json`
- `drums.mid`
- `drums.stats.json`
- `drums.alphatex`
- `drums.gp`
- `drums.edited.gp` (saved back after title/artist edits in the browser)

## Development and testing

```bash
# Frontend type check / build
cd app/web && npm run typecheck && npm run build

# Backend and script syntax checks
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/drum_worker.py \
  scripts/drum_midi_to_alphatex.py scripts/detect_tempo.py scripts/dev.py \
  scripts/launch_app.py scripts/components.py scripts/release.py
```

E2E requires both frontend and backend to be running and local test media:

```bash
cd app/web && node scripts/e2e.mjs
```

- `e2e.mjs` uploads `data/input/norwegian-wood-30s.wav` by default; override with `E2E_AUDIO`
- Runs headless by default; override the page URL with `XDRUMER_WEB_URL` and the Chrome path with `CHROME_PATH`
- There are no unit tests; focused checks can use headless Playwright against the DOM / `window.__xdrumerApi`. Keep temporary scripts in the system temp directory, never in the repo
- Pure frontend style/layout changes only need `typecheck + build`; run focused headless checks for transcription, playback, alphaTab, file APIs, or job-flow changes

## Known limitations

1. Only 4/4 and a 16th-note grid are handled; triplets/swing are not
2. BPM is detected locally by Beat This! on the original mix; weak rhythms or tempo changes may be inaccurate, and failed tempo detection falls back to a 120 BPM grid
3. Only GP7 is exported (no GP5); the drum score is read-only and only title/artist can be edited
4. This version does not accept pre-separated drum stems and does not support old XBass projects
5. Separation is fixed to local `htdemucs`; separation failure aborts the job with no full-mix fallback
6. Long-audio chunking may introduce minor boundary differences; very short or quiet passages may yield empty scores or a few false hits
7. No manual dynamics/accent/ornament editing, and none are inferred from model confidence

## License and acknowledgements

This project is licensed under the **MIT License**; see the root `LICENSE`. Third-party components follow their respective licenses:

- Dettato: **Apache-2.0 (code + weights)**, commercial use allowed (uses the `kobimusic/dettato-drums` drum model)
- Demucs: code MIT; check the weight and training-data terms before commercial use
- alphaTab: MPL-2.0
- Beat This! and model weights: follow upstream licenses
- Bravura font: SIL OFL; see the LICENSE in the generated soundfont directory

Thanks to [kobimusic/dettato](https://github.com/kobimusic/dettato),
[Demucs](https://github.com/facebookresearch/demucs),
[alphaTab](https://www.alphatab.net/),
[Guitar Pro](https://www.guitar-pro.com/), and all open-source audio transcription projects.

> The repository does not include copyrighted audio; `data/input/` and `data/output/` are ignored by default. Only process audio you have the rights to use.
