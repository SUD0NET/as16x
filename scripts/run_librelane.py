#!/usr/bin/env python3
"""`librelane` with the custom art-insert step registered (used by the Makefile)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import art_step  # noqa: F401,E402  (registers Custom.InsertArt)
from librelane.__main__ import cli  # noqa: E402

if __name__ == "__main__":
    sys.argv[0] = "librelane"
    cli()
