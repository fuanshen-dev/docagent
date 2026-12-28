"""對照測試：讓 deckagent 用指定模型做一題，記下耗時、用量與程式檢查結果。

    python tests/bench/run.py <pptx|docx|xlsx> <local|cloud> <模型名> [標籤]

題目在 tests/bench/tasks/<類型>.md（## brief 與 ## source 兩段）。成品與過程放在
tests/bench/out/<類型>/<標籤或模型名>/，最後印一行 JSON 摘要並寫進該資料夾的 result.json。
用的是專案 .env 的 LiteLLM 設定（會真的呼叫模型）。
"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
kind, mode, model = sys.argv[1], sys.argv[2], sys.argv[3]
label = sys.argv[4] if len(sys.argv) > 4 else model
out = HERE / "out" / kind / label
shutil.rmtree(out, ignore_errors=True)
out.parent.mkdir(parents=True, exist_ok=True)
os.environ["DECK_JOBS_DIR"] = str(HERE / "jobs")
os.environ["DECK_DATA_DIR"] = str(HERE / "data")
sys.path.insert(0, str(ROOT))
import settings, agent, llm   # noqa: E402

task = (HERE / "tasks" / f"{kind}.md").read_text(encoding="utf-8")
brief = task.split("## brief", 1)[1].split("## source", 1)[0].strip()
source = task.split("## source", 1)[1].strip()

# 測試時直接指定模型：把它放進該組清單的最前面（只影響這個行程）
key = "LITELLM_MODEL_CLOUD" if mode == "cloud" else "LITELLM_MODEL"
os.environ[key] = ",".join([model] + [m for m in settings.env(key).split(",") if m.strip() and m.strip() != model])
os.environ["RUN_MODE_SWITCH"] = "1"

job_id = agent.create_job(f"bench-{kind}-{label}", kind=kind, mode=mode, model=model)
d = agent.job_dir(job_id)
(d / "input" / "source.md").write_text(source, encoding="utf-8")
(d / "brief.md").write_text(brief + "\n", encoding="utf-8")
t0 = time.time()
agent.send(job_id, f"請依工作守則製作這份{agent.KINDS[kind]['label']}。需求在 brief.md，來源在 input/。\n\n" + brief, {"acct": "bench", "ip": "127.0.0.1"})
while agent.is_running(job_id):
    time.sleep(2)
events = agent.read_events(job_id)
meta = agent.load_meta(job_id)
target = d / agent.KINDS[kind]["file"]
check = None
if target.exists():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "check.py"), str(target)], capture_output=True, text=True, encoding="utf-8")
    try:
        check = json.loads(r.stdout)
    except ValueError:
        check = {"errors": ["check.py 沒有輸出：" + (r.stderr or "")[-300:]], "warnings": []}
shutil.copytree(d, out, ignore=shutil.ignore_patterns(".ctx"))
done = [e for e in events if e["kind"] == "done"]
res = {"kind": kind, "model": meta.get("model"), "label": label, "seconds": round(time.time() - t0),
       "turns": sum(e.get("turns", 0) for e in done), "tokens": meta.get("tokens"), "cost": meta.get("cost"),
       "produced": target.exists(), "pages": len(list((d / "render").glob("page-*.png"))) if (d / "render").is_dir() else 0,
       "viewed_images": sum(1 for e in events if e["kind"] == "tool" and e["text"].startswith("看成品圖")),
       "errors": [e["text"][:300] for e in events if e["kind"] == "error"],
       "check_errors": (check or {}).get("errors"), "check_warnings": (check or {}).get("warnings"),
       "final": next((e["text"] for e in reversed(events) if e["kind"] == "text"), "")[:1500]}
(out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(res, ensure_ascii=False))
