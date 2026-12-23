<p align="center">
  <img src="app/web/public/favicon.svg" width="112" height="112" alt="XBass">
</p>

<p align="center">
  <a href="README.md">中文</a> | <a href="README.en.md">English</a>
</p>

> Local audio → bass tab → Guitar Pro 7. Everything runs on your machine; nothing is uploaded to the cloud.

XBass is a local-first audio-to-bass-tab tool: it separates the bass stem with Demucs, transcribes it with Dettato, detects tempo with Beat This!, converts MIDI to alphaTex, and lets you render, edit, audition, and export Guitar Pro 7 tabs in the browser. No account is required, and your audio never leaves your machine.

![XBass main window after transcription: stem waveform, pipeline progress, and editable score](docs/ui-main.png)

## Features

- **Local processing**: Demucs + Dettato run in the background after upload; audio is never uploaded
- **Separate, then transcribe**: split the mix into drums / bass / vocals / other and transcribe only the bass stem; preview each stem on the result page with volume, mute, waveform seeking, and off / scrub / follow sync with the score
- **Two-step flow**: choosing a file only prepares the job; processing starts after you confirm the key and bass string count and click "Start transcription"
- **Five-stage progress bar**: separation → transcription → BPM detection → fingering/tab conversion → GP generation, with per-stage timing and status, job cancellation, global / job logs, and trash recovery
- **Long-audio protection**: automatic chunking based on available memory, overlapping merge, MPS cache cleanup, and a memory watchdog
- **Key**: automatic original-key detection (major / minor); transpose across 12 major and 12 minor keys
- **4-string / 5-string bass**: choose standard four-string (EADG) or five-string (BEADG) before upload, or switch later in the score info panel
- **Browser editing and playback**: standard notation + tab switch and an independent numbered-notation (jianpu) toggle; click a note to change string / fret, undo, or play from that note; transport with metronome, count-in, loop, 0.5–2x speed, and drag-to-select bar-range looping
- **Timbre**: switch bass timbres and audition them from the top transport without losing your playback position
- **Preferences**: restore the last project on launch, completion chime, customizable shortcuts, stem preview settings, data / log folder shortcuts, built-in changelog and About page
- **Export**: GP7 and PDF (Chinese text renders correctly); edited `.gp` files are saved back into the project directory
- **MCP integration**: use the standalone `xbass-mcp` server to let AI clients (WorkBuddy, Claude, etc.) call the local XBass transcriber

## Download and install

Download the latest package from [Releases](https://gitee.com/kevin95/xbass/releases); do not download the source archive.

- **macOS (Apple M-series only)**: download `XBass-<version>-mac-arm64.dmg`, open it, and drag XBass into Applications. Only Apple Silicon (M-series) Macs are supported — Intel Macs are not supported; macOS 14+ is required. The app is not signed / notarized; if macOS blocks the first launch, right-click the app → "Open".
- **Windows x64**: download `XBass-<version>-win-x64.zip`, extract it, and double-click `XBass.cmd`. If SmartScreen appears, choose "More info" → "Run anyway".

Requirements: macOS 14+ with an Apple M-series chip (Intel Macs are not supported) or Windows 10/11 x64; 16GB RAM recommended. Current releases ship as a **slim package** (about 36–69MB): on first launch, a web wizard downloads the inference engine, models, Node, and ffmpeg (Windows with an NVIDIA GPU can choose CUDA, about 2.4GB; CPU is about 560MB), after which it works offline. Components and projects stay in your user folder (macOS `~/Library/Application Support/XBass`, Windows `%LOCALAPPDATA%\XBass`); overwriting an installation keeps your data.

To run from source, develop, or build packages yourself, see [Development and configuration](docs/DEVELOPMENT.md) and [Packaging](docs/PACKAGING.md).

## Usage

1. Open XBass and drag in or choose audio (mp3 / wav / flac / m4a / aac / ogg / aiff / mkv / webm, etc.)
2. Choose a key (default "Original key (auto-detect)") and bass string count on the right of the pipeline, then click "Start transcription"
3. Wait for the five stages to finish; expand "Job log" for troubleshooting, or cancel the job at any time
4. Play the score, change timbre or playback speed, drag-select bars to loop, or audition drums / bass / vocals / other individually in the stem bar below
5. Click a note in the score to change its string / fret in the "Selected note" panel; edit song title and artist under "Score info"
6. Switch score layout, numbered notation, and stem-to-score sync under "Score settings"; the gear button opens "Preferences" for shortcuts, preview settings, and startup behavior
7. Use the "Export" menu to download `.gp` or `.pdf`; edited versions are also saved back to `bass.edited.gp` in the project folder
8. Jobs can be deleted on hover or dragged into the trash (logical delete); restore from the trash dialog, while "Empty trash" permanently deletes them

![Preferences: global settings, shortcuts, and stem preview](docs/ui-preferences.png)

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

## Known limitations

1. BPM is detected locally by Beat This!; weak rhythms, tempo changes, or drumless songs may be inaccurate
2. Only 4/4 and a sixteenth-note grid are handled (short notes are kept on a thirty-second grid); triplets / swing are not supported. Fingering is a DP approximation (low-position preference + fewer position shifts), not optimal performance fingering
3. Articulation detection (hammer-ons, pull-offs, slides, grace notes, ghost notes, dead notes, etc.) is still unreliable and is not considered supported yet
4. Only GP7 is exported; GP5 is not supported
5. Long-audio chunking and separation fallback may introduce boundary differences or extra harmonics; each project uses about 70MB (bass.wav + three MP3 stems)
6. Separation always uses local `htdemucs`; there is no cloud fine-separation option, and mixes with very unclear bass transcribe poorly
7. Packages cover only Apple Silicon macOS and Windows x64, are unsigned and not notarized, and Windows builds are cross-built on macOS with structural checks only — not yet fully verified on real Windows hardware; there is no auto-update, so upgrade by overwriting the installation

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

## More docs

- [Development and configuration](docs/DEVELOPMENT.md) (Chinese): running from source, dev / app modes, environment variables, project layout, tests
- [API](docs/API.md) (Chinese): local HTTP endpoints and curl examples
- [Packaging](docs/PACKAGING.md) (Chinese): slim / offline package builds and first-launch component installation
- [V1.0.4 release notes](docs/releases/V1.0.4.md) (Chinese): artifact, platform requirements, and verification record
- [Changelog](docs/changelog/V1.0.4.md) (Chinese): current version V1.0.4 (more versions under `docs/changelog/`)
