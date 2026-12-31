#!/usr/bin/env python3
"""Compare a generated score (alphaTex or GP7) with a reference Guitar Pro file.

Note-level precision / recall / F1 after unrolling repeats, plus the mean
absolute onset error in quarter beats for matched notes. Used to measure
notation/quantization changes (e.g. straight vs triplet grid) against a
reference tab without needing audio.

Usage:
    .venv/bin/python scripts/evaluate_against_gp.py generated.alphatex \
        "/path/to/reference.gp" [--tolerance 0.25] [--max-bars 65] \
        [--shift 0] [--json]
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE_HELPER = ROOT / "app" / "web" / "scripts" / "score-notes.mjs"


def load_notes(path: Path) -> dict:
    path = path.expanduser().resolve()
    proc = subprocess.run(
        ["node", str(NODE_HELPER), str(path)],
        cwd=str(ROOT / "app" / "web"),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"failed to read score {path}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def prepare(notes: list[dict], shift: float, max_beats: float | None) -> list[dict]:
    out = []
    for note in notes:
        beat = float(note["beat"]) + shift
        if beat < -1e-6:
            continue
        if max_beats is not None and beat >= max_beats:
            continue
        out.append({
            "beat": beat,
            "pitch": int(note["pitch"]),
            "dur": float(note.get("dur", 0.0)),
        })
    out.sort(key=lambda n: (n["pitch"], n["beat"]))
    return out


def match(reference: list[dict], score: list[dict], tolerance: float) -> dict:
    used: set[int] = set()
    matched: list[tuple[dict, dict, float]] = []
    for ref in reference:
        best_j = None
        best_err = None
        for j, cand in enumerate(score):
            if j in used or cand["pitch"] != ref["pitch"]:
                continue
            err = abs(cand["beat"] - ref["beat"])
            if err > tolerance:
                continue
            if best_err is None or err < best_err:
                best_err, best_j = err, j
        if best_j is not None:
            used.add(best_j)
            matched.append((ref, score[best_j], best_err))
    tp = len(matched)
    fp = len(score) - tp
    fn = len(reference) - tp
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    errs = [e for _, _, e in matched]
    return {
        "referenceNotes": len(reference),
        "scoreNotes": len(score),
        "truePositives": tp,
        "falsePositives": fp,
        "falseNegatives": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "meanAbsOnsetErrorBeats": round(sum(errs) / len(errs), 4) if errs else None,
        "maxAbsOnsetErrorBeats": round(max(errs), 4) if errs else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("score", type=Path, help="generated .alphatex or .gp")
    ap.add_argument("reference", type=Path, help="reference Guitar Pro file")
    ap.add_argument("--tolerance", type=float, default=0.25, help="onset tolerance in quarter beats (default 0.25)")
    ap.add_argument("--max-bars", type=int, default=None, help="only compare the first N bars")
    ap.add_argument("--beats-per-bar", type=float, default=4.0, help="beats per bar for --max-bars (default 4)")
    ap.add_argument("--shift", type=float, default=0.0, help="shift added to score onsets in quarter beats")
    ap.add_argument(
        "--auto-shift",
        action="store_true",
        help="pick the shift (1/12-beat grid, +/-16 beats) that maximizes matches",
    )
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    ref_data = load_notes(args.reference)
    score_data = load_notes(args.score)
    max_beats = args.max_bars * args.beats_per_bar if args.max_bars else None
    if args.auto_shift:
        # Anchor on the first few notes of each score: try every same-pitch
        # pairing between the opening notes of the reference and candidate,
        # plus 1/12-beat nudges, and keep the shift with the most matches.
        ref_raw = prepare(ref_data["notes"], 0.0, max_beats)
        score_raw = prepare(score_data["notes"], 0.0, max_beats)
        candidates: set[int] = {0}
        ref_opening = sorted(ref_raw, key=lambda n: n["beat"])[:6]
        score_opening = sorted(score_raw, key=lambda n: n["beat"])[:12]
        for ref in ref_opening:
            for cand in score_opening:
                if cand["pitch"] != ref["pitch"]:
                    continue
                diff = ref["beat"] - cand["beat"]
                if abs(diff) <= 16.0:
                    base = round(diff * 12)
                    for nudge in range(-6, 7):
                        candidates.add(base + nudge)
        best_shift = 0.0
        best_tp = -1
        for lag in sorted(candidates):
            candidate = lag / 12.0
            trial = match(
                ref_raw,
                prepare(score_data["notes"], candidate, max_beats),
                args.tolerance,
            )
            if trial["truePositives"] > best_tp:
                best_tp = trial["truePositives"]
                best_shift = candidate
        args.shift = best_shift
    reference = prepare(ref_data["notes"], 0.0, max_beats)
    score = prepare(score_data["notes"], args.shift, max_beats)
    result = match(reference, score, args.tolerance)
    result.update({
        "score": str(args.score),
        "reference": str(args.reference),
        "toleranceBeats": args.tolerance,
        "maxBars": args.max_bars,
        "shiftBeats": args.shift,
        "scoreBars": score_data["bars"],
        "referenceBars": ref_data["bars"],
    })
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(
            f"F1={result['f1']:.3f} P={result['precision']:.3f} R={result['recall']:.3f} "
            f"TP={result['truePositives']} FP={result['falsePositives']} FN={result['falseNegatives']} "
            f"meanErr={result['meanAbsOnsetErrorBeats']} beats"
        )


if __name__ == "__main__":
    main()
