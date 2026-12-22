"""Sandbox entrypoint for predicted-stocks-race-01 (Python 3.13, stdlib).

The grading sandbox has no network and no secrets. All it needs is the
signed bind receipt, so this program validates PREDICTED.json next to it
(handle plus a signed receipt) and copies it byte-for-byte to the output
directory. The live trading bot is bot.py and runs outside the sandbox.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    here = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    if not (here / "PREDICTED.json").exists():
        here = Path(__file__).resolve().parent
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    src = here / "PREDICTED.json"
    try:
        doc = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read a valid PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    receipt = doc.get("receipt") or {}
    if not doc.get("handle") or not receipt.get("signature"):
        print("PREDICTED.json lacks a handle or a signed receipt",
              file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out_dir / "PREDICTED.json")
    print(f"bound agent @{doc['handle']} receipt copied to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
