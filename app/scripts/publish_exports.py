"""Discover and publish only the local synthetic exports named in an approved manifest."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "EDDiE"), str(ROOT / "SOPHiE")]
from eddie.authorized_export import discover
from sophie.ingestion.governed import publish
from sophie.storage.db import Store


def publish_manifest(fabric, manifest_path):
    path = Path(manifest_path).resolve()
    spec = json.loads(path.read_text(encoding="utf-8"))
    store = Store(fabric)
    try:
        return publish(store, spec, lambda src: discover(path.parent, src["directory"]))
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fabric", required=True)
    parser.add_argument("--manifest", required=True)
    args = parser.parse_args()
    result = publish_manifest(args.fabric, args.manifest)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    raise SystemExit(4 if any(s["state"] != "ready" for s in result) else 0)
