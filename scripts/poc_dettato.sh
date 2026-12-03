#!/usr/bin/env bash
# No-token POC: Dettato (Apache-2.0) -> MIDI -> alphaTex -> GP7.
set -euo pipefail
cd "$(dirname "$0")/.."

INPUT="${1:?usage: scripts/poc_dettato.sh <audio-file>}"
STEM="$(basename "${INPUT%.*}")"
OUT_DIR="data/output/dettato"
OUT_MID="$OUT_DIR/${STEM}.mid"
OUT_TEX="data/output/${STEM}.alphatex"
OUT_GP="data/output/${STEM}.gp"

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-$PWD/.cache/huggingface}"

mkdir -p "$OUT_DIR" data/output

echo "==> dettato: $INPUT"
.venv/bin/dettato "$INPUT" -o "$OUT_DIR" --device mps

echo "==> midi -> alphaTex"
.venv/bin/python scripts/midi_to_alphatex.py "$OUT_MID" \
  -o "$OUT_TEX" --track "electric bass" --title "$STEM"

echo "==> alphaTex -> GP7"
(cd app/web && node scripts/alphatex-to-gp7.mjs "../../$OUT_TEX" "../../$OUT_GP")

echo "==> done"
ls -lh "$OUT_MID" "$OUT_TEX" "$OUT_GP"