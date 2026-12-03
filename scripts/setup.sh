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
  echo "==> ffmpeg not found (optional for WAV; recommended for mp3/m4a)"
  echo "    brew install ffmpeg"
fi

echo "==> Python 3.11"
uv python install 3.11

echo "==> Python venv + engines"
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e vendor/muscriptor
uv pip install --python .venv/bin/python -e vendor/dettato

echo "==> backend venv"
(cd app/backend && uv venv --python 3.11 && uv pip install -e .)

echo "==> node deps"
if [ -f app/web/package.json ]; then
  (cd app/web && npm install --no-audit --no-fund)
fi

echo "==> done"
echo "no-token POC: scripts/poc_dettato.sh data/input/your-song.wav"
echo "MuScriptor:   export HF_TOKEN=hf_xxx; scripts/poc_muscriptor.sh data/input/your-song.wav"