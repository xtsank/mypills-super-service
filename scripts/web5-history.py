#!/usr/bin/env python3
"""Preserve real Prometheus blocks from the two completed WebLab 5 runs."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / ".tools/monitoring/web5-prometheus"
PROJECTS = (
    "mypills-lab5-exp-6-1795434662",
    "mypills-lab5-exp-12-1795434975",
)


def import_blocks(source, destination, imported):
    added = 0
    for metadata in sorted(source.glob("*/meta.json")):
        block = json.loads(metadata.read_text())
        uid = block["ulid"]
        if uid != metadata.parent.name:
            raise ValueError(f"Invalid Prometheus block: {metadata}")
        if uid in imported:
            continue
        target = destination / uid
        if not target.exists():
            temporary = destination / (uid + ".importing")
            shutil.copytree(metadata.parent, temporary, dirs_exist_ok=True)
            temporary.rename(target)
        imported.add(uid)
        added += 1
    return added


def main():
    DESTINATION.mkdir(parents=True, exist_ok=True)
    ledger = DESTINATION.parent / "web5-imported-blocks.json"
    imported = set(json.loads(ledger.read_text())) if ledger.exists() else set()
    for project in PROJECTS:
        archive = ROOT / "benchmark-results" / project / "prometheus-tsdb"
        if not list(archive.glob("*/meta.json")):
            archive.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="web5-history-") as temporary:
                # docker cp also works with stopped containers. Original volumes stay untouched.
                subprocess.run([
                    "docker", "cp", project + "-prometheus-1:/prometheus/.", temporary,
                ], check=True)
                source = Path(temporary)
                blocks = list(source.glob("*/meta.json"))
                if not blocks:
                    raise ValueError(f"{project}: no persisted Prometheus blocks found")
                for metadata in blocks:
                    shutil.copytree(metadata.parent, archive / metadata.parent.name)
        added = import_blocks(archive, DESTINATION, imported)
        # Record imported IDs even after Prometheus compacts the original blocks.
        temporary = ledger.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(sorted(imported)) + "\n")
        temporary.replace(ledger)
        print(f"{project}: импортировано блоков — {added}")
    print("История WebLab №5 подготовлена. Оба исходных тома сохранены.")


if __name__ == "__main__":
    main()
