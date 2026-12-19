"""CLI loop entrypoint for the Cauldron Work Order runner."""

import argparse
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


def _poll_once(
    process_fn: Callable[[Path, Path], Any],
    repo_root: Path,
    board_root: Path,
    *,
    announce_empty: bool,
) -> None:
    if (tel := process_fn(repo_root, board_root)) is not None:
        verdict = tel.reviewer.verdict if tel.reviewer else "N/A"
        print(
            f"[runner] Finished {tel.order_id} | verdict={verdict} | duration={tel.duration_s}s",
            flush=True,
        )
    elif announce_empty:
        print("[runner] No queued Work Orders (or board is paused).", flush=True)


def run_cli(process_fn: Callable[[Path, Path], Any]) -> None:
    """Parse CLI args and run --once or --watch polling loop."""
    p = argparse.ArgumentParser(description="Cauldron Work Order runner")
    p.add_argument("--once", action="store_true")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--interval", type=float, default=5.0)
    p.add_argument("--repo-root", type=Path, default=Path())
    p.add_argument("--board-root", type=Path, default=Path("work_orders"))
    args = p.parse_args()
    if not args.once and not args.watch:
        return p.print_help()
    repo_root, board_root = args.repo_root.resolve(), args.board_root.resolve()
    if args.once:
        return _poll_once(process_fn, repo_root, board_root, announce_empty=True)
    while True:
        try:
            _poll_once(process_fn, repo_root, board_root, announce_empty=False)
        except Exception as exc:  # noqa: BLE001
            print(f"[runner] Error: {exc}", flush=True)
        time.sleep(args.interval)
