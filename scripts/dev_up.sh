#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

bash scripts/build_third_party.sh

docker compose --project-directory infra build
docker compose --project-directory infra up --pull never -d

echo "全栈已用本地镜像启动（未拉取远程镜像）"
