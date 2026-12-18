#!/usr/bin/env python3
"""selftest.py - 离线自测 handoff_guard.py（不需要启动 CodeBuddy）

用法: python selftest.py
会在临时目录里构造 transcript 并逐个事件调用脚本, 检查退出码与输出。
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HOOK = str(Path(__file__).resolve().parent / "handoff_guard.py")
T = Path(tempfile.mkdtemp(prefix="handoff_selftest_"))
(T / ".codebuddy" / "handoff").mkdir(parents=True)

BASE_RECORDS = [
    {"type": "user", "message": {"role": "user", "content": "把均线计算改成增量更新"}},
    {"type": "assistant", "message": {"role": "assistant", "usage": {
        "input_tokens": 1000, "cache_read_input_tokens": 500,
        "cache_creation_input_tokens": 0, "output_tokens": 200},
        "content": [
            {"type": "text", "text": "先看 ma.py"},
            {"type": "tool_use", "name": "Read", "input": {"file_path": "C:/p/ma.py"}},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "C:/p/ma.py"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q tests/test_ma.py"}},
            {"type": "tool_use", "name": "TodoWrite", "input": {"todos": [
                {"content": "改 ma.py 增量计算", "status": "completed"},
                {"content": "补边界测试", "status": "in_progress"}]}},
        ]}},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "增量部分已改完，测试还差边界用例。"}]}},
]


def write_transcript(name, usage_tokens=None):
    recs = json.loads(json.dumps(BASE_RECORDS))
    if usage_tokens is not None:
        recs[1]["message"]["usage"] = {
            "input_tokens": usage_tokens, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0, "output_tokens": 0}
    p = T / name
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs), encoding="utf-8")
    return str(p)


def run(ev, extra_env=None):
    env = dict(os.environ, CODEBUDDY_PROJECT_DIR=str(T),
               HANDOFF_WINDOW_TOKENS="100000", HANDOFF_STOP_PCT="80")
    if extra_env:
        env.update(extra_env)
    p = subprocess.run([sys.executable, HOOK], input=json.dumps(ev).encode("utf-8"),
                       capture_output=True, env=env, timeout=20)
    return p.returncode, p.stdout.decode("utf-8", "replace").strip()


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + detail) if detail else ""))
    return cond


ok = True
low = write_transcript("low.jsonl", 40000)     # 40% -> 不提醒
high = write_transcript("high.jsonl", 90000)   # 90% -> 提醒
higher = write_transcript("higher.jsonl", 99000)  # +10% -> 再提醒

# 1) Stop 低于阈值
rc, out = run({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": low, "cwd": str(T)})
ok &= check("Stop 低于阈值无输出", rc == 0 and out == "", f"rc={rc}")

# 2) Stop 超阈值 -> 提醒 + 写交接单
rc, out = run({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": high, "cwd": str(T)})
j = json.loads(out) if out.startswith("{") else {}
ok &= check("Stop 超阈值给 systemMessage", rc == 0 and "systemMessage" in j and "90%" in j.get("systemMessage", ""),
            j.get("systemMessage", "")[:60])
ok &= check("交接单已生成", (T / ".codebuddy" / "handoff" / "s1.md").exists())
ok &= check("PENDING 已写入", (T / ".codebuddy" / "handoff" / "PENDING.json").exists())

# 3) 同用量再次 Stop 不刷屏
rc, out = run({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": high, "cwd": str(T)})
ok &= check("同用量不重复提醒", rc == 0 and out == "")

# 4) 用量明显增长 -> 再提醒一次
rc, out = run({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": higher, "cwd": str(T)})
ok &= check("用量+10% 再提醒", rc == 0 and out.startswith("{"))

# 5) 新会话 SessionStart(clear) 消费 PENDING 并注入
rc, out = run({"hook_event_name": "SessionStart", "source": "clear", "session_id": "s2", "cwd": str(T)})
j = json.loads(out) if out.startswith("{") else {}
ctx = j.get("hookSpecificOutput", {}).get("additionalContext", "")
ok &= check("SessionStart 注入交接单指针", rc == 0 and "s1.md" in ctx, ctx[:50])
ok &= check("PENDING 已消费", not (T / ".codebuddy" / "handoff" / "PENDING.json").exists())

# 6) 同会话恢复不消费（重新造一个 PENDING）
run({"hook_event_name": "Stop", "session_id": "s3", "transcript_path": high, "cwd": str(T)})
rc, out = run({"hook_event_name": "SessionStart", "source": "startup", "session_id": "s3", "cwd": str(T)})
ok &= check("同 session_id 不消费", out == "")

# 7) PreCompact(auto) 阻止一次, 第二次放行
rc, out = run({"hook_event_name": "PreCompact", "trigger": "auto", "session_id": "s3",
               "transcript_path": high, "cwd": str(T)})
ok &= check("PreCompact auto 拦截", rc == 2 and "已阻止自动压缩" in out, f"rc={rc}")
rc, out = run({"hook_event_name": "PreCompact", "trigger": "auto", "session_id": "s3",
               "transcript_path": high, "cwd": str(T)})
ok &= check("PreCompact 第二次放行", rc == 0)

# 8) 手动 /compact 不拦
rc, out = run({"hook_event_name": "PreCompact", "trigger": "manual", "session_id": "s4",
               "transcript_path": high, "custom_instructions": "x", "cwd": str(T)})
ok &= check("PreCompact manual 放行", rc == 0)

# 9) 没有 usage 时按文件大小粗估（不会崩）
plain = T / "plain.jsonl"
plain_recs = json.loads(json.dumps(BASE_RECORDS))
plain_recs[1]["message"].pop("usage", None)
plain.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in plain_recs), encoding="utf-8")
rc, out = run({"hook_event_name": "Stop", "session_id": "s5", "transcript_path": str(plain), "cwd": str(T)},
              {"HANDOFF_WINDOW_TOKENS": "1", "HANDOFF_STOP_PCT": "80"})
ok &= check("无 usage 走粗估", rc == 0 and out.startswith("{") and "粗估" in out)

# 10) HANDOFF_DISABLE=1 全放行
rc, out = run({"hook_event_name": "PreCompact", "trigger": "auto", "session_id": "s6",
               "transcript_path": high, "cwd": str(T)}, {"HANDOFF_DISABLE": "1"})
ok &= check("HANDOFF_DISABLE 放行", rc == 0 and out == "")

# 11) 交接单内容
md = (T / ".codebuddy" / "handoff" / "s1.md").read_text(encoding="utf-8")
for kw in ("最近用户请求", "改动过的文件", "ma.py", "pytest", "[x]", "[ ]", "增量部分已改完"):
    ok &= check(f"交接单含 {kw}", kw in md)

print("\nALL PASS" if ok else "\nSOME FAILED")
print("TMP:", T)
sys.exit(0 if ok else 1)
