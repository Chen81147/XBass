#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

export UV_DEFAULT_INDEX="${UV_DEFAULT_INDEX:-https://mirrors.aliyun.com/pypi/simple}"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"

echo "==> checking tools"
command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/"; exit 1; }
command -v node >/dev/null || { echo "node 22+ is required"; exit 1; }
command -v git >/dev/null || { echo "git is required"; exit 1; }

if ! command -v ffmpeg >/dev/null; then
  echo "==> ffmpeg not found on PATH; installing imageio-ffmpeg as the bundled decoder"
  echo "    (optional: brew install ffmpeg to prefer a system ffmpeg)"
fi

echo "==> Python 3.11"
uv python install 3.11

echo "==> Python venv + engines"
uv venv --python 3.11 .venv

if [ -d vendor/dettato ]; then
  uv pip install --python .venv/bin/python -e vendor/dettato
else
  echo "vendor/dettato is missing. See README '获取第三方源码'." >&2
  exit 1
fi

if [ -d vendor/muscriptor ]; then
  uv pip install --python .venv/bin/python -e vendor/muscriptor
else
  echo "==> vendor/muscriptor not found; skipping optional MuScriptor"
fi

# Beat This! runs locally to detect the BPM of the original recording. It is
# small (~77 MB checkpoint, fetched on first use) and does not upload audio.
uv pip install --python .venv/bin/python "beat-this>=1.1,<2"

# ffmpeg decoder for mp3/m4a/webm. The backend prefers XBASS_FFMPEG and a
# system ffmpeg, then falls back to the binary shipped by this package, so a
# fresh source checkout can decode MP3s without brew.
uv pip install --python .venv/bin/python "imageio-ffmpeg==0.8.2"

# Demucs separates the uploaded mix into drums/bass/vocals/other before
# transcription, so Dettato only hears the bass. The htdemucs weights (~80 MB)
# are fetched from HuggingFace on first use (HF_ENDPOINT/HF_HOME apply).
uv pip install --python .venv/bin/python "demucs==4.1.0"

# Worker memory watchdog / process probes; the backend also lists it, but the
# worker scripts run with this venv.
uv pip install --python .venv/bin/python "psutil>=5.9"

echo "==> backend venv"
(cd app/backend && uv venv --python 3.11 && uv pip install -e .)

echo "==> node deps"
if [ -f app/web/package.json ]; then
  (cd app/web && npm install --no-audit --no-fund)
fi

echo "==> done"
echo "no-token POC: scripts/poc_dettato.sh data/input/your-song.wav"
echo "MuScriptor:   export HF_TOKEN=hf_xxx; scripts/poc_muscriptor.sh data/input/your-song.wav"