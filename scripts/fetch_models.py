#!/usr/bin/env python3
"""Download the model weights XBass needs, and materialize a portable cache.

The release build bundles a Hugging Face cache so the installed app never needs
the network. HF stores snapshots as symlinks into ``blobs/``; Windows zip files
and read-only app bundles do not handle those well, so ``materialize`` copies
the snapshot files as real files and drops ``blobs/``. Offline lookups only need
``refs/`` and ``snapshots/``.

Examples:
  .venv/bin/python scripts/fetch_models.py --out .cache/huggingface
  .venv/bin/python scripts/fetch_models.py --materialize \
      .cache/huggingface dist-release/work/models
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path

# Repos used by the pipeline. MuScriptor/assets only needs the Beat This!
# checkpoint; the other repos are small snapshots.
REPOS: dict[str, list[str] | None] = {
    "kobimusic/dettato": None,
    "kobimusic/dettato-evidence": None,
    "kobimusic/dettato-grouper": None,
    "kobimusic/dettato-drums": None,
    "adefossez/HTDemucs": None,
    "MuScriptor/assets": ["beat_this-final0.ckpt"],
}


def download(cache_dir: Path) -> None:
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    try:
        from huggingface_hub import snapshot_download
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(
            "huggingface_hub is missing; run with the pipeline venv "
            f"(.venv/bin/python). {exc}"
        ) from exc

    cache_dir.mkdir(parents=True, exist_ok=True)
    for repo, patterns in REPOS.items():
        print(f"==> {repo}", flush=True)
        snapshot_download(
            repo_id=repo,
            cache_dir=str(cache_dir / "hub"),
            allow_patterns=patterns,
        )


# Old experiments left this in the developer cache; it is not used by the
# pipeline and would add ~100MB to every release.
SKIP_REPOS = {"models--adefossez--HTDemucs-ft"}


def materialize(src: Path, dest: Path) -> int:
    """Copy ``src``'s HF cache into ``dest`` without symlinks or blobs.

    Returns the number of repo snapshots copied.
    """
    hub = src / "hub"
    if not hub.is_dir():
        raise SystemExit(f"no Hugging Face cache at {hub}")

    dest_hub = dest / "hub"
    dest_hub.mkdir(parents=True, exist_ok=True)
    copied = 0
    for repo in sorted(hub.glob("models--*")):
        if repo.name in SKIP_REPOS:
            continue
        snapshots = repo / "snapshots"
        if not snapshots.is_dir() or not any(snapshots.iterdir()):
            continue
        target = dest_hub / repo.name
        refs = repo / "refs"
        if refs.is_dir():
            shutil.copytree(refs, target / "refs", dirs_exist_ok=True)
        for snap in snapshots.iterdir():
            if not snap.is_dir():
                continue
            out = target / "snapshots" / snap.name
            for file in snap.rglob("*"):
                if not file.is_file():
                    continue
                rel = file.relative_to(snap)
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, out / rel)
            copied += 1
        print(f"    {repo.name}: {len(list((target / 'snapshots').iterdir()))} snapshot(s)")

    (dest / "CACHEDIR.TAG").write_text(
        "Signature: 8a477f597d28d172789f06886806bc55\n"
        "# This file is a cache directory tag created by XBass.\n",
        encoding="utf-8",
    )
    return copied


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(".cache/huggingface"),
        help="HF_HOME cache to download into",
    )
    parser.add_argument(
        "--materialize",
        nargs=2,
        metavar=("SRC", "DEST"),
        help="copy SRC cache into DEST as real files (no symlinks/blobs)",
    )
    args = parser.parse_args()
    if args.materialize:
        src, dest = (Path(p) for p in args.materialize)
        count = materialize(src, dest)
        print(f"materialized {count} snapshot(s) into {dest}")
        return 0
    download(args.out)
    print(f"done: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
