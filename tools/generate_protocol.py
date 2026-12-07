"""Regenerate the schema for persisted events using the Python protocol."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from loop.protocol import SCHEMA


def generate():
    schema = ROOT / "harness" / "protocol.schema.json"
    schema.write_text(json.dumps(SCHEMA, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    generate()
