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

BASS_INPUT="$INPUT"
DETTATO_MODE="auto"
AUDIO_ARG=()
if [ "${XBASS_SEPARATE:-1}" != "0" ]; then
  STEM_DIR="data/output/stems/$STEM"
  echo "==> demucs separation: $INPUT"
  .venv/bin/python scripts/separate_worker.py "$INPUT" \
    --out "$STEM_DIR" \
    --model "${XBASS_SEPARATOR_MODEL:-htdemucs}" \
    --max-rss-mb "${XBASS_MAX_WORKER_MB:-8192}"
  BASS_INPUT="$STEM_DIR/bass.wav"
  DETTATO_MODE="bass"
  AUDIO_ARG=(--audio "$BASS_INPUT")
fi

echo "==> dettato worker: $BASS_INPUT ($DETTATO_MODE)"
.venv/bin/python scripts/dettato_worker.py "$BASS_INPUT" \
  --out "$OUT_DIR" --mode "$DETTATO_MODE" \
  --max-rss-mb "${XBASS_MAX_WORKER_MB:-8192}"

TEMPO_JSON="data/output/${STEM}.tempo.json"
if .venv/bin/python scripts/detect_tempo.py "$INPUT" -o "$TEMPO_JSON"; then
  TEMPO_ARG=(--tempo-json "$TEMPO_JSON")
else
  echo "==> tempo detection failed; using the MIDI tempo"
  TEMPO_ARG=()
fi

echo "==> midi -> alphaTex"
.venv/bin/python scripts/midi_to_alphatex.py "$OUT_MID" \
  -o "$OUT_TEX" --track "electric bass" --title "$STEM" "${AUDIO_ARG[@]}" "${TEMPO_ARG[@]}"

echo "==> alphaTex -> GP7"
(cd app/web && node scripts/alphatex-to-gp7.mjs "../../$OUT_TEX" "../../$OUT_GP")

echo "==> done"
ls -lh "$OUT_MID" "$OUT_TEX" "$OUT_GP"