#!/usr/bin/env python3
"""install.py - 把 handoff_guard.py 装到 ~/.codebuddy 并合并 hooks 到 settings.json

用法:
    python install.py            # 安装/升级(可重复执行, 幂等)
    python install.py --project  # 装到当前目录的 .codebuddy 而不是用户级
    python install.py --uninstall
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent / "handoff_guard.py"
CMD = 'python "$HOME/.codebuddy/hooks/handoff_guard.py"'
CMD_PROJ = 'python "$CODEBUDDY_PROJECT_DIR/.codebuddy/hooks/handoff_guard.py"'

HOOK_SPECS = {
    "PreCompact": [{"matcher": "auto", "hooks": [{"type": "command", "command": CMD, "timeout": 20}]}],
    "SessionStart": [{"matcher": "startup|clear", "hooks": [{"type": "command", "command": CMD, "timeout": 20}]}],
    "Stop": [{"hooks": [{"type": "command", "command": CMD, "timeout": 20}]}],
}


def is_ours(entry):
    return "handoff_guard.py" in json.dumps(entry, ensure_ascii=False)


def target_base(project):
    if project:
        return Path.cwd() / ".codebuddy"
    return Path.home() / ".codebuddy"


def main():
    project = "--project" in sys.argv
    uninstall = "--uninstall" in sys.argv
    base = target_base(project)
    hooks_dir = base / "hooks"
    dst = hooks_dir / "handoff_guard.py"
    settings = base / "settings.json"

    data = {}
    if settings.exists():
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
        except Exception:
            print(f"[install] {settings} 不是合法 JSON, 中止, 请先手工检查")
            sys.exit(1)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        print(f"[install] {settings} 中 hooks 不是对象, 中止")
        sys.exit(1)

    # 1) 清掉旧的我们的条目
    for ev in list(hooks.keys()):
        kept = [e for e in hooks[ev] if not is_ours(e)]
        if kept:
            hooks[ev] = kept
        else:
            del hooks[ev]

    if uninstall:
        if dst.exists():
            dst.unlink()
        if settings.exists():
            backup = settings.with_suffix(".json.bak-" + time.strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(settings, backup)
            settings.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[install] 已移除 hooks, 原文件备份到 {backup}")
        print("[install] 卸载完成（交接单目录 .codebuddy/handoff 未删除, 可自行清理）")
        return

    # 2) 安装脚本 + 合并配置
    hooks_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SRC, dst)
    cmd = CMD_PROJ if project else CMD
    specs = json.loads(json.dumps(HOOK_SPECS).replace(CMD, cmd))
    for ev, entries in specs.items():
        hooks.setdefault(ev, []).extend(entries)
    if settings.exists():
        backup = settings.with_suffix(".json.bak-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(settings, backup)
        print(f"[install] 原 settings 备份: {backup}")
    base.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[install] 脚本: {dst}")
    print(f"[install] 配置: {settings}（已写入 PreCompact / SessionStart / Stop）")
    print("[install] 重启 CodeBuddy Code, 并在会话里用 /hooks 确认三条已启用")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    main()
