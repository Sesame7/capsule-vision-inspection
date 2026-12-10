"""Offline verification of an existing local Audit store and independent checkpoints."""

import argparse
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from .application._audit_integrity import Checkpoint, sqlite_files, verify_file
from .configuration._io import atomic_write


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Path to a closed audit.sqlite3")
    parser.add_argument(
        "--against",
        type=Path,
        metavar="FILE",
        help="Require this independently retained checkpoint",
    )
    parser.add_argument(
        "--checkpoint-out",
        type=Path,
        metavar="NEW_FILE",
        help="Write the verified head to a new file",
    )
    args = parser.parse_args(argv)
    try:
        expected = (
            Checkpoint.parse(args.against.read_text(encoding="ascii"))
            if args.against
            else None
        )
        head = verify_file(args.database, expected)
        if args.checkpoint_out:
            if args.checkpoint_out.resolve() in sqlite_files(args.database.resolve()):
                raise ValueError(
                    "Choose a checkpoint file separate from the Audit store and its sidecars"
                )
            atomic_write(
                args.checkpoint_out,
                (head.line() + "\n").encode("ascii"),
                exclusive=True,
            )
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Audit verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"Verified {head.line()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
