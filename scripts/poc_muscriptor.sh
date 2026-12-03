#!/usr/bin/env bash
# MuScriptor POC. Requires HF_TOKEN after accepting the CC BY-NC model license.
set -euo pipefail
cd "$(dirname "$0")/.."

INPUT="${1:?usage: scripts/poc_muscriptor.sh <audio-file> [model]}"
MODEL="${2:-small}"
INSTRUMENTS="${INSTRUMENTS:-electric_bass,acoustic_bass}"
STEM="$(basename "${INPUT%.*}")"
OUT_MID="data/output/${STEM}.mid"
OUT_TEX="data/output/${STEM}.alphatex"

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-$PWD/.cache/huggingface}"

mkdir -p data/output

echo "==> transcribe: $INPUT (model=$MODEL, instruments=$INSTRUMENTS)"
.venv/bin/muscriptor transcribe "$INPUT" \
  --instruments "$INSTRUMENTS" \
  --model "$MODEL" \
  --device mps \
  --detect-tempo best-effort \
  --format midi \
  -o "$OUT_MID"

echo "==> midi -> alphaTex"
.venv/bin/python scripts/midi_to_alphatex.py "$OUT_MID" \
  -o "$OUT_TEX" --track "bass" --title "$STEM"

echo "==> alphaTex -> GP7"
(cd app/web && node scripts/alphatex-to-gp7.mjs "../../$OUT_TEX" "../../data/output/${STEM}.gp")

echo "==> done"
ls -lh "$OUT_MID" "$OUT_TEX" "data/output/${STEM}.gp"