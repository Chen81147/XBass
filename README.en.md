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

- **Pipeline**: separation → transcription → tempo detection → MIDI-to-tab → export to an editable Guitar Pro 7 file; supports job cancellation, global / per-job logs, and trash recovery
- **Stem preview**: split the mix into drums, bass, vocals, and other; supports volume, mute, waveform dragging, and off / scrub / follow sync with the score; open the local stem folder directly
- **Long-audio protection**: automatic chunking based on available memory, overlapping merge, MPS cache cleanup, and a memory watchdog
- **Browser playback**: switch between standard notation and tab, toggle numbered notation (jianpu); transport with metronome, count-in, loop, 0.5–2x speed, and bar-range looping
- **Key switching**: automatic original-key detection (major / minor); transpose across 12 major and 12 minor keys
- **4-string / 5-string bass**: choose standard four-string (EADG) or five-string (BEADG) before upload, or switch later in the score info panel
- **Timbre**: switch bass timbres and audition them from the top transport without losing your playback position
- **Preferences**: restore the last project on launch, completion chime, customizable shortcuts, stem preview settings, data / log folder shortcuts, built-in changelog and About page
- **Export**: editable `.gp` and `.pdf` files (Chinese text renders correctly); the current version is also saved back to the project folder
- **MCP integration**: use the standalone `xbass-mcp` server to let AI clients (WorkBuddy, OpenCode, etc.) call the local XBass transcriber

## Download and install

Download the latest package from [Releases](https://gitee.com/kevin95/xbass/releases); do not download the source archive.

- **macOS (Apple M-series only)**: download `XBass-<version>-mac-arm64.dmg`, open it, and drag XBass into Applications. Only Apple Silicon (M-series) Macs are supported; macOS 14+ is required. The app is unsigned; if macOS blocks the first launch, right-click XBass → Open (on macOS 15+, use System Settings → Privacy & Security → Security → "Open Anyway").
- **Windows x64 (NVIDIA GPU recommended)**: download `XBass-<version>-win-x64.zip`, extract it, and double-click `XBass.cmd`. If SmartScreen appears, choose "More info" → "Run anyway".

Requirements: macOS 14+ (Apple Silicon only) or Windows 10/11 x64; 16 GB RAM recommended. On first launch, a web wizard downloads the inference engine, models, Node, and ffmpeg (Windows with an NVIDIA GPU can choose CUDA, about 2.4GB; CPU is about 560MB), after which it works offline. Components and projects stay in your user folder (macOS `~/Library/Application Support/XBass`, Windows `%LOCALAPPDATA%\XBass`); overwriting an installation keeps your data.

To run from source, develop, or build packages yourself, see [Development and configuration](docs/DEVELOPMENT.md) and [Packaging](docs/PACKAGING.md).

## Usage

1. Open XBass and drag in or choose audio (mp3 / wav / flac / m4a / aac / ogg / aiff / mkv / webm, etc.)
2. Choose a key (default "Original key (auto-detect)") and bass string count on the right of the pipeline, then click "Start transcription"
3. Wait for the five stages to finish; expand "Job log" for troubleshooting, or cancel the job at any time
4. Play the score, change timbre or playback speed, drag-select bars to loop, or audition drums / bass / vocals / other individually in the stem bar below
5. Edit song title and artist under "Score info"; switch score layout, numbered notation, and stem-to-score sync under "Score settings"
6. The gear button opens "Preferences" for shortcuts, preview settings, and startup behavior
7. Use the "Export" menu to download `.gp` or `.pdf`; the current version is also saved back to `bass.edited.gp` in the project folder
8. Jobs can be deleted on hover or dragged into the trash; restore from the trash dialog, while "Empty trash" permanently deletes them

![Preferences: global settings, shortcuts, and stem preview](docs/ui-preferences.png)

### MCP (AI client integration)

Use the standalone [`xbass-mcp`](https://gitee.com/kevin95/xbass-mcp) server to let AI clients call the local XBass transcriber. Start XBass first, and prepare Node.js ≥ 18.17 and Git (not yet published to npm; do not use `npx xbass-mcp`).

```bash
git clone https://gitee.com/kevin95/xbass-mcp.git
cd xbass-mcp && npm install && npm run build
node dist/index.js init   # prints the MCP client config; merge it and restart or refresh your client
```

Tool list, port settings, and troubleshooting: [xbass-mcp README](https://gitee.com/kevin95/xbass-mcp#tools).

## Known limitations

1. BPM is detected locally by Beat This!; weak rhythms, tempo changes, or drumless songs may be inaccurate
2. Common meters (4/4, 3/4, 2/4, 5/4, 6/8) are detected automatically and bars follow the detected meter, falling back to 4/4 when uncertain; ordinary notes snap to a sixteenth-note grid, while ornaments may keep thirty-second resolution. Triplets / swing are not supported. Fingering is a DP approximation (low-position preference + fewer position shifts), not optimal performance fingering
3. Articulation detection (hammer-ons, pull-offs, slides, grace notes, ghost notes, dead notes, etc.) is still unreliable and is not considered supported yet
4. Only GP7 is exported; GP5 is not supported
5. Long-audio chunking and separation fallback may introduce boundary differences or extra harmonics; each project uses about 70MB (bass.wav + three MP3 stems)
6. Separation always uses local `htdemucs`; there is no cloud fine-separation option, and mixes with very unclear bass transcribe poorly
7. Packages cover only Apple Silicon macOS and Windows x64, are unsigned and not notarized, and Windows builds are cross-built on macOS with structural checks only — not yet fully verified on real Windows hardware; there is no auto-update, so upgrade by overwriting the installation
8. In-browser string / fret note editing is not available in this release; continue editing exported files in Guitar Pro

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
