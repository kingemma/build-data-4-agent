#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-.venv/Scripts/python.exe}"
if [ ! -x "$PYTHON" ]; then PYTHON="python3"; fi

echo "== 1. MANIFEST commit 校验 =="
"$PYTHON" - <<'PY'
import subprocess
import yaml

with open('third_party/MANIFEST.yaml', encoding='utf-8') as handle:
    manifest = yaml.safe_load(handle)

for project in manifest['projects']:
    commit = project.get('commit')
    if not commit:
        continue
    path = project['path']
    current = subprocess.check_output(
        ['git', '-C', path, 'rev-parse', 'HEAD'], text=True
    ).strip()
    if current != commit:
        raise SystemExit(f"HEAD 不匹配: {path} 期望 {commit} 实际 {current}")
    print(f"OK {project['name']} @ {commit[:8]}")
PY

echo "== 2. 禁公网依赖 grep =="
if grep -RInE '(pip install (vus|graphiti-core|mcp)|docker pull|@latest)' \
    --include='*.py' --include='Dockerfile*' --include='*.sh' \
    --include='pyproject.toml' --include='package.json' --include='MANIFEST.yaml' \
    --exclude='verify_offline.sh' \
    core adapters scripts infra pyproject.toml web/package.json third_party/MANIFEST.yaml \
    2>/dev/null; then
  echo "发现公网依赖引用" >&2
  exit 1
fi

echo "== 3. Python 测试 =="
"$PYTHON" -m pytest -q

echo "== 4. 里程碑评测 =="
for milestone in m0 m1 m2 m3 phase1 phase2 phase3 phase4 phase5 phase6 phase7; do
  "$PYTHON" "evaluations/runners/check_${milestone}.py"
done

echo "== 5. 前端离线构建 =="
if command -v node >/dev/null 2>&1; then
  pnpm --dir web install --offline --frozen-lockfile
  pnpm --dir web build
else
  cmd.exe /c "cd web && pnpm install --offline --frozen-lockfile && pnpm build"
fi

echo "ALL OFFLINE CHECKS PASSED"
