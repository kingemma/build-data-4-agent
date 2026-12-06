#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-.venv/Scripts/python.exe}"
if [ ! -x "$PYTHON" ]; then PYTHON="python3"; fi

mkdir -p third_party/artifacts

"$PYTHON" - <<'PY'
import subprocess
import yaml

with open('third_party/MANIFEST.yaml', encoding='utf-8') as handle:
    manifest = yaml.safe_load(handle)

for project in manifest['projects']:
    if project.get('status') not in {'cloned', 'installed_editable'}:
        print(f"SKIP {project['name']}: status={project.get('status')}")
        continue
    command = project.get('build')
    if not command:
        continue
    print(f"BUILD {project['name']}")
    subprocess.run(command, shell=True, check=True)
PY
