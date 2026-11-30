# -*- coding: utf-8 -*-
r"""评测跑批脚本：把 eval/questions.json 里的题依次喂给 stage4_agent。

每题启动一个独立的 stage4_agent 进程（干净状态，互不污染），
从 stdout 解析工具调用行和最终回答，追加写入 eval/results.jsonl。

用法（PowerShell，在项目根目录）：
    & "..\.venv\Scripts\python.exe" eval\eval_runner.py           # 全部 10 题
    & "..\.venv\Scripts\python.exe" eval\eval_runner.py A1 B4     # 只跑指定题
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PY_EXE = os.path.join(os.path.dirname(ROOT), ".venv", "Scripts", "python.exe")
AGENT = os.path.join(ROOT, "stage4_agent.py")
KEY_FILE = os.path.join(ROOT, "api_key.txt")
RESULTS = os.path.join(HERE, "results.jsonl")
TIMEOUT = 300  # 每题超时（秒）

TOOL_RE = re.compile(r"->\s*调用工具：(\S+)")


def load_key() -> str:
    with open(KEY_FILE, encoding="utf-8-sig") as f:
        key = f.readline().strip()
    if not key.startswith("sk-"):
        raise RuntimeError("api_key.txt 第一行不是 sk- 开头的密钥")
    return key


def run_one(q: dict) -> dict:
    """跑一题，返回结构化结果。"""
    env = os.environ.copy()
    env["DEEPSEEK_API_KEY"] = load_key()
    env["PYTHONIOENCODING"] = "utf-8"
    # 与 run_stage4.ps1 一致：清代理，避免干扰 API 直连
    env.pop("HTTP_PROXY", None)
    env.pop("HTTPS_PROXY", None)
    env["HTTP_PROXY"] = ""
    env["HTTPS_PROXY"] = ""

    t0 = time.time()
    try:
        proc = subprocess.run(
            [PY_EXE, "-X", "utf8", AGENT, q["question"]],
            cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT, env=env,
        )
        out = proc.stdout or ""
        err = (proc.stderr or "")[-800:]  # 只保留尾部，防止超长
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        out, err, rc = "", f"TIMEOUT after {TIMEOUT}s", -9
    elapsed = round(time.time() - t0, 1)

    tools = TOOL_RE.findall(out)
    answer = extract_answer(out)

    return {
        "id": q["id"],
        "answerable": q["answerable"],
        "question": q["question"],
        "n_tool_calls": len(tools),
        "tools": tools,
        "answer": answer,
        "elapsed_s": elapsed,
        "returncode": rc,
        "stderr_tail": err,
        "ts": datetime.now().isoformat(timespec="seconds"),
    }


def extract_answer(out: str) -> str:
    """从 stdout 拼出最终回答：去掉准备日志/工具行，保留文本流。"""
    lines = []
    in_answer = False
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("[准备]") or s.startswith("[你]"):
            in_answer = False
            continue
        if s.startswith("[退出]"):
            break
        if "调用工具" in line or s.startswith("(") and "完成)" in s:
            continue
        if s.startswith("[研究员4]"):
            in_answer = True
            line = line.split("[研究员4]", 1)[1]
        if in_answer:
            lines.append(line)
    return "\n".join(lines).strip()


def main() -> None:
    with open(os.path.join(HERE, "questions.json"), encoding="utf-8") as f:
        data = json.load(f)
    all_q = data["questions"]

    only = set(sys.argv[1:])  # 支持只跑指定题：eval_runner.py A1 B4
    todo = [q for q in all_q if not only or q["id"] in only]

    print(f"共 {len(todo)} 题待跑：{[q['id'] for q in todo]}\n")
    for i, q in enumerate(todo, 1):
        print(f"===== [{i}/{len(todo)}] {q['id']} {q['question'][:30]}... =====")
        rec = run_one(q)
        with open(RESULTS, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"  工具调用 {rec['n_tool_calls']} 次 {rec['tools']}")
        print(f"  耗时 {rec['elapsed_s']}s  rc={rec['returncode']}")
        print(f"  回答前 120 字: {rec['answer'][:120]!r}\n")

    print(f"完成。结果已追加到 {RESULTS}")


if __name__ == "__main__":
    main()
