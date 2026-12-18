#!/usr/bin/env python3
"""handoff_guard.py - CodeBuddy Code hook (PreCompact / Stop / SessionStart)

设计目标: 在上下文快满时, 不靠模型摘要续命, 而是落一份确定性交接单,
然后你 /clear 开新会话, 新会话自动读交接单继续。

事件行为:
  Stop        : 回合结束的安全点检查上下文用量; 达到阈值 -> 写交接单 + 提醒开新会话(不阻塞)
  PreCompact  : 自动压缩即将触发时的兜底; exit 2 阻止本次压缩(每会话最多拦一次), 同时刷新交接单
  SessionStart: 新会话(startup/clear)发现待消费交接单 -> 注入指针, 让新会话先读

环境变量(均可选):
  HANDOFF_WINDOW_TOKENS  上下文窗口大小, 默认 200000
  HANDOFF_STOP_PCT       Stop 提醒阈值百分比, 默认 80
  HANDOFF_DISABLE=1      完全禁用(所有事件直接放行)

任何异常一律放行(exit 0), 永不阻塞主流程。
"""
import json
import os
import sys
import time
from pathlib import Path

MAX_PROMPTS = 8
MAX_CMDS = 20
MAX_FILES = 40
MAX_TEXT = 800
PENDING_TTL = 86400  # 交接单 24h 内有效


# ---------------------------------------------------------------- 基础工具

def project_dir(ev):
    for k in ("CODEBUDDY_PROJECT_DIR", "CLAUDE_PROJECT_DIR"):
        v = os.environ.get(k)
        if v:
            return Path(v)
    return Path(ev.get("cwd") or os.getcwd())


def handoff_dir(proj):
    return proj / ".codebuddy" / "handoff"


def rel(p, proj):
    try:
        return str(Path(p).resolve().relative_to(proj.resolve()))
    except Exception:
        return str(p)


def read_event():
    raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
    try:
        ev = json.loads(raw)
        return ev if isinstance(ev, dict) else {}
    except Exception:
        return {}


def iter_records(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def env_int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except Exception:
        return default


# ---------------------------------------------------------------- 用量估算

def usage_tokens(path):
    """返回 (tokens, source). 优先取 transcript 中最后一次 assistant.usage,
    没有则按文件字节数粗估(标记为 estimate)。"""
    total = None
    size = 0
    try:
        size = os.path.getsize(path)
    except OSError:
        pass
    for rec in iter_records(path):
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        u = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
        if not u:
            continue
        try:
            t = sum(int(u.get(k) or 0) for k in (
                "input_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens", "output_tokens"))
        except Exception:
            continue
        if t > 0:
            total = t
    if total is not None:
        return total, "usage"
    return int(size / 4.0), "estimate"


# ---------------------------------------------------------------- 交接单

def collect(path):
    prompts, cmds, todos = [], [], []
    files = {}
    last_text = ""
    for rec in iter_records(path):
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        role = msg.get("role") or rec.get("type")
        content = msg.get("content")
        if role == "user":
            if isinstance(content, str):
                texts = [content]
            elif isinstance(content, list):
                texts = [b.get("text") or "" for b in content
                         if isinstance(b, dict) and b.get("type") == "text"]
            else:
                texts = []
            for t in texts:
                t = t.strip()
                if not t or t.startswith("<") or "交接单" in t[:100]:
                    continue
                prompts.append(t)
        elif role == "assistant":
            if isinstance(content, str):
                blocks = [{"type": "text", "text": content}]
            elif isinstance(content, list):
                blocks = content
            else:
                blocks = []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text":
                    tx = (b.get("text") or "").strip()
                    if tx:
                        last_text = tx
                elif bt == "tool_use":
                    name = b.get("name") or ""
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit", "str_replace_editor"):
                        fp = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
                        if fp:
                            files[fp] = files.get(fp, 0) + 1
                    elif name in ("Bash", "PowerShell", "shell", "run"):
                        c = inp.get("command")
                        if isinstance(c, str) and c.strip():
                            cmds.append(" ".join(c.split())[:180])
                    elif name == "TodoWrite":
                        td = inp.get("todos")
                        if isinstance(td, list):
                            todos = [t for t in td if isinstance(t, dict)]
    return prompts, files, cmds, last_text, todos


def trunc(s, n=MAX_TEXT):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n] + " …(截断)"


def build_md(ev, proj, sid, out_path):
    prompts, files, cmds, last_text, todos = collect(ev.get("transcript_path") or "")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    rel_out = rel(out_path, proj)
    L = [f"# 交接单 · {sid}", ""]
    L.append(f"- 生成时间: {now}")
    L.append(f"- 项目目录: {proj}")
    L.append(f"- 旧会话找回: `codebuddy --resume {sid}`（或用 /resume 选）")
    L.append(f"- 本文件: `{rel_out}`")
    L.append("")
    L.append("## 新会话开场（复制粘贴）")
    L.append("")
    L.append(f"先读 `{rel_out}`，按「未完成 / 下一步」继续；不要重读无关文件，每完成一项更新该文件。")
    L.append("")
    L.append("## 最近用户请求（旧 → 新）")
    L.append("")
    for p in prompts[-MAX_PROMPTS:]:
        L.append(f"- {trunc(p, 400)}")
    if not prompts:
        L.append("- （无）")
    L.append("")
    L.append("## 改动过的文件（按次数）")
    L.append("")
    if files:
        for fp, n in sorted(files.items(), key=lambda kv: -kv[1])[:MAX_FILES]:
            L.append(f"- `{rel(fp, proj)}` ×{n}")
    else:
        L.append("- （无）")
    L.append("")
    L.append("## 执行过的命令（最近，新 → 旧）")
    L.append("")
    if cmds:
        for c in reversed(cmds[-MAX_CMDS:]):
            L.append(f"- `{c}`")
    else:
        L.append("- （无）")
    L.append("")
    L.append("## 待办（最后一次 TodoWrite）")
    L.append("")
    if todos:
        for t in todos:
            mark = "x" if t.get("status") == "completed" else " "
            L.append(f"- [{mark}] {t.get('content') or t.get('subject') or ''}")
    else:
        L.append("- （无，请从「最近用户请求」和「最后一条回复」自行补全）")
    L.append("")
    L.append("## 最后一条回复（截断）")
    L.append("")
    L.append(trunc(last_text, 1200) if last_text else "（无）")
    L.append("")
    return "\n".join(L)


def write_handoff(ev, proj, sid):
    hdir = handoff_dir(proj)
    hdir.mkdir(parents=True, exist_ok=True)
    out = hdir / f"{sid}.md"
    out.write_text(build_md(ev, proj, sid, out), encoding="utf-8")
    (hdir / "PENDING.json").write_text(
        json.dumps({"session_id": sid, "path": str(out), "ts": time.time()}, ensure_ascii=False),
        encoding="utf-8")
    return out


# ---------------------------------------------------------------- 事件处理

def handle_stop(ev, proj):
    """回合结束检查用量; 到阈值就提醒, 不阻塞停止。"""
    if ev.get("stop_hook_active"):
        return 0
    tp = ev.get("transcript_path") or ""
    if not tp or not os.path.exists(tp):
        return 0
    sid = ev.get("session_id") or "unknown"
    window = env_int("HANDOFF_WINDOW_TOKENS", 200000)
    pct = env_int("HANDOFF_STOP_PCT", 80)
    tokens, src = usage_tokens(tp)
    if tokens < window * pct / 100.0:
        return 0
    hdir = handoff_dir(proj)
    hdir.mkdir(parents=True, exist_ok=True)
    warned = hdir / f"{sid}.warned"
    last = 0
    if warned.exists():
        try:
            last = int(warned.read_text(encoding="utf-8").strip() or 0)
        except Exception:
            last = 0
    if last and tokens * 100 < last * 110:
        return 0  # 已提醒过且没明显增长, 不重复刷屏
    out = write_handoff(ev, proj, sid)
    warned.write_text(str(tokens), encoding="utf-8")
    used_pct = min(99, int(tokens * 100 / max(1, window)))
    tag = "" if src == "usage" else "（按文件大小粗估）"
    msg = (f"[handoff] 上下文约 {used_pct}%{tag}（{tokens} / {window} tokens）。"
           f"交接单已写: {rel(out, proj)}。建议现在 /clear 开新会话继续，"
           "新会话会自动读它；若继续留在本会话，下一次自动压缩将放行。")
    print(json.dumps({"continue": True, "systemMessage": msg}, ensure_ascii=False))
    return 0


def handle_precompact(ev, proj):
    if (ev.get("trigger") or "auto") != "auto":
        return 0
    sid = ev.get("session_id") or "unknown"
    hdir = handoff_dir(proj)
    hdir.mkdir(parents=True, exist_ok=True)
    flag = hdir / f"{sid}.blocked"
    if flag.exists():
        return 0  # 本会话已拦过一次, 再次触发放行, 避免死锁
    out = write_handoff(ev, proj, sid)
    flag.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    rel_out = rel(out, proj)
    sys.stdout.write(
        "\n[handoff] 已阻止自动压缩（避免摘要丢细节后重读停摆）。\n"
        f"[handoff] 交接单: {rel_out}\n"
        f"[handoff] 下一步: 输入 /clear 开新会话, 钩子会自动注入交接单指针; "
        f"或新会话首句: 先读 {rel_out}，按未完成项继续。\n"
        "[handoff] 若坚持留在本会话, 下一次自动压缩将放行。\n"
    )
    sys.stdout.flush()
    return 2


def handle_session_start(ev, proj):
    if (ev.get("source") or "startup") not in ("startup", "clear"):
        return 0
    hdir = handoff_dir(proj)
    pend = hdir / "PENDING.json"
    if not pend.exists():
        return 0
    try:
        info = json.loads(pend.read_text(encoding="utf-8"))
    except Exception:
        pend.unlink(missing_ok=True)
        return 0
    if info.get("session_id") == ev.get("session_id"):
        return 0  # 同一会话恢复, 不消费
    if time.time() - float(info.get("ts") or 0) > PENDING_TTL:
        pend.unlink(missing_ok=True)
        return 0
    p = Path(info.get("path") or "")
    if not p.exists():
        pend.unlink(missing_ok=True)
        return 0
    pend.unlink(missing_ok=True)
    rel_out = rel(p, proj)
    ctx = (f"检测到上一会话的交接单：{rel_out}。先用 Read 读取它，按其中「未完成 / 下一步」继续；"
           "不要重读无关文件，完成后更新该文件。")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                              "additionalContext": ctx}}, ensure_ascii=False))
    return 0


def main():
    try:  # Windows 管道默认 GBK, 统一成 UTF-8 避免客户端收到乱码
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ev = read_event()
    if os.environ.get("HANDOFF_DISABLE") == "1":
        sys.exit(0)
    name = ev.get("hook_event_name") or ""
    proj = project_dir(ev)
    try:
        if name == "Stop":
            code = handle_stop(ev, proj)
        elif name == "PreCompact":
            code = handle_precompact(ev, proj)
        elif name == "SessionStart":
            code = handle_session_start(ev, proj)
        else:
            code = 0
    except Exception as e:  # 任何异常都不阻塞主流程
        sys.stderr.write(f"[handoff_guard] {e}\n")
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
