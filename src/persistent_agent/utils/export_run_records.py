"""Copy all persistent_agent run records from an experiment directory while excluding ``work/`` workspaces.

Usage:
    python src/persistent_agent/utils/export_run_records.py \
        outputs/persistent_agent/chaii_p8_1228_1631 \
        /path/to/archive/chaii_p8_1228_1631

    # Overwrite/merge into an existing destination directory:
    python src/persistent_agent/utils/export_run_records.py \
        outputs/persistent_agent/chaii_p8_1228_1631 \
        /path/to/archive/chaii_p8_1228_1631 \
        --overwrite
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

EXCLUDED_DIRS = {"work", "__pycache__"}


def _ignore_workspaces(directory: str, entries: list[str]) -> set[str]:
    """Skip agent workspace directories (e.g., ``run_0/work``) and bytecode caches."""
    base = Path(directory)
    return {name for name in entries if name in EXCLUDED_DIRS and (base / name).is_dir()}


def export_run_records(src_dir: Path, dst_dir: Path, *, overwrite: bool = False) -> tuple[int, int]:
    """Copy everything under *src_dir* to *dst_dir* except ``work/`` directories.

    Returns ``(file_count, total_bytes)`` copied into *dst_dir*.
    """
    src = src_dir.resolve()
    dst = dst_dir.resolve()
    if not src.is_dir():
        raise NotADirectoryError(f"Source directory does not exist: {src}")
    if dst == src or dst.is_relative_to(src):
        raise ValueError(f"Destination {dst} cannot be inside source {src}")
    if dst.exists() and any(dst.iterdir()) and not overwrite:
        raise FileExistsError(f"Destination already exists and is non-empty: {dst} (pass --overwrite to merge/replace)")

    shutil.copytree(src, dst, ignore=_ignore_workspaces, dirs_exist_ok=overwrite)

    files = [p for p in dst.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    return len(files), total_bytes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("src_dir", type=Path, help="Experiment or run directory (e.g. outputs/persistent_agent/chaii_p8_1228_1631)")
    parser.add_argument("dst_dir", type=Path, help="Target directory to store copied run records")
    parser.add_argument("--overwrite", action="store_true", help="Allow copying into an existing non-empty destination")
    args = parser.parse_args()

    file_count, total_bytes = export_run_records(args.src_dir, args.dst_dir, overwrite=args.overwrite)
    size_mb = total_bytes / (1024 * 1024)
    print(f"Copied {file_count} files ({size_mb:.2f} MiB) from {args.src_dir} -> {args.dst_dir} (excluded: {sorted(EXCLUDED_DIRS)})")


if __name__ == "__main__":
    main()
