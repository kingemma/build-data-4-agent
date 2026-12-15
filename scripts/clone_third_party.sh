#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-.venv/Scripts/python.exe}"
if [ ! -x "$PYTHON" ]; then PYTHON="python3"; fi

"$PYTHON" - <<'PY'
import os
import re
import subprocess
import yaml

# Windows 默认 MAX_PATH=260，且 NTFS 文件名不允许 <>:"|?* 等字符。
# core.longpaths 让 Git for Windows 走 Unicode 长路径 API；
# 含非法字符的路径只能临时关闭 protectNTFS 跳过校验，并明确告警。
IS_WINDOWS = os.name == 'nt'
GIT = ['git', '-c', 'core.longpaths=true']
NTFS_INVALID = re.compile(r'[<>:"|?*\x00-\x1f]')


def git(*args, capture=False, allow_failure=False):
    result = subprocess.run([*GIT, *args], capture_output=capture, text=capture)
    if result.returncode != 0 and not allow_failure:
        detail = (result.stderr or '').strip() if capture else ''
        raise SystemExit(
            f"git 失败: {' '.join(args)}\n{detail}\n"
            "若为 'Filename too long'，请确认 Git 已启用 core.longpaths"
        )
    return result


def invalid_paths(path, commit):
    if not IS_WINDOWS:
        return []
    tree = git('-C', path, 'ls-tree', '-r', '--name-only', commit,
               capture=True).stdout.splitlines()
    return [item for item in tree if NTFS_INVALID.search(item)]


def checkout(path, commit, name, *, force=False):
    bad = invalid_paths(path, commit)
    args = ['-C', path]
    if bad:
        print(f"WARN {name}: {len(bad)} 个路径含 NTFS 非法字符，Windows 无法创建",
              flush=True)
        args += ['-c', 'core.protectNTFS=false']
    args.append('checkout')
    if force:
        args.append('-f')
    args.append(commit)
    result = git(*args, allow_failure=bool(bad))
    head = git('-C', path, 'rev-parse', 'HEAD', capture=True).stdout.strip()
    if head != commit:
        git('-C', path, 'update-ref', 'HEAD', commit, capture=True)
    if bad and result.returncode != 0:
        print(f"WARN {name}: 仅非法路径未落盘，HEAD 已固定到 {commit[:8]}", flush=True)


with open('third_party/MANIFEST.yaml', encoding='utf-8') as handle:
    manifest = yaml.safe_load(handle)

for project in manifest['projects']:
    commit = project.get('commit')
    if not commit:
        print(f"SKIP {project['name']}: 未固定 commit")
        continue
    name, path = project['name'], project['path']
    if subprocess.run(['git', '-C', path, 'rev-parse', '--git-dir'],
                      capture_output=True).returncode == 0:
        # 局部持久化，保证该仓库后续所有 git 命令（含离线校验）都能处理长路径。
        git('-C', path, 'config', 'core.longpaths', 'true', capture=True)
        current = git('-C', path, 'rev-parse', 'HEAD', capture=True).stdout.strip()
        if current == commit:
            print(f"OK {name} @ {commit[:8]}")
            continue
        # clone 成功但 checkout 失败会留下 HEAD 指向默认分支的残留仓库；
        # 按 MANIFEST 固定 commit 恢复，而不是要求手工删除重来。
        print(f"RESTORE {name}: {current[:8]} -> {commit[:8]}", flush=True)
        checkout(path, commit, name, force=True)
        restored = git('-C', path, 'rev-parse', 'HEAD', capture=True).stdout.strip()
        if restored != commit:
            raise SystemExit(f"HEAD 未恢复到固定 commit: {path} 实际 {restored}")
        print(f"OK {name} @ {commit[:8]}")
        continue
    # --no-checkout 避免 clone 内部检出默认分支时再次触发长路径/非法路径失败。
    git('-c', 'http.sslBackend=openssl', 'clone', '--filter=blob:none',
        '--no-checkout', project['repo'], path)
    git('-C', path, 'config', 'core.longpaths', 'true', capture=True)
    checkout(path, commit, name)
    print(f"CLONED {name} @ {commit[:8]}")
PY
