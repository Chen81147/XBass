#!/usr/bin/env bash
# No-token POC: Dettato (Apache-2.0) -> MIDI -> alphaTex -> GP7.
# Uses the same memory-safe worker as the web app (chunked long audio).
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

INPUT="${1:?usage: scripts/poc_dettato.sh <audio-file>}"
STEM="$(basename "${INPUT%.*}")"
OUT_DIR="data/output/dettato"
OUT_MID="$OUT_DIR/bass.mid"
OUT_TEX="data/output/${STEM}.alphatex"
OUT_GP="data/output/${STEM}.gp"

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-$PWD/.cache/huggingface}"

mkdir -p "$OUT_DIR" data/output

echo "==> dettato worker: $INPUT"
.venv/bin/python scripts/dettato_worker.py "$INPUT" \
  --out "$OUT_DIR" --max-rss-mb "${XBASS_MAX_WORKER_MB:-8192}"

echo "==> midi -> alphaTex"
.venv/bin/python scripts/midi_to_alphatex.py "$OUT_MID" \
  -o "$OUT_TEX" --track "electric bass" --title "$STEM"

echo "==> alphaTex -> GP7"
(cd app/web && node scripts/alphatex-to-gp7.mjs "../../$OUT_TEX" "../../$OUT_GP")

echo "==> done"
ls -lh "$OUT_MID" "$OUT_TEX" "$OUT_GP"