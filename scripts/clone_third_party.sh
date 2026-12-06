#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-.venv/Scripts/python.exe}"
if [ ! -x "$PYTHON" ]; then PYTHON="python3"; fi

"$PYTHON" - <<'PY'
import subprocess
import yaml

with open('third_party/MANIFEST.yaml', encoding='utf-8') as handle:
    manifest = yaml.safe_load(handle)

for project in manifest['projects']:
    commit = project.get('commit')
    if not commit:
        print(f"SKIP {project['name']}: 未固定 commit")
        continue
    path = project['path']
    if subprocess.run(['git', '-C', path, 'rev-parse', '--git-dir'],
                      capture_output=True).returncode == 0:
        current = subprocess.check_output(
            ['git', '-C', path, 'rev-parse', 'HEAD'], text=True
        ).strip()
        if current == commit:
            print(f"OK {project['name']} @ {commit[:8]}")
            continue
        raise SystemExit(f"HEAD 不匹配: {path} 期望 {commit} 实际 {current}")
    subprocess.run(
        ['git', '-c', 'http.sslBackend=openssl', 'clone', '--filter=blob:none',
         project['repo'], path], check=True
    )
    subprocess.run(['git', '-C', path, 'checkout', commit], check=True)
    print(f"CLONED {project['name']} @ {commit[:8]}")
PY
