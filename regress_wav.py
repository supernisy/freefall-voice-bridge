"""回归：voice_sample.wav 全链路 + gate 用例。"""
import subprocess, sys, os
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
env = dict(os.environ); env["PYTHONIOENCODING"] = "utf-8"
r = subprocess.run([sys.executable, "voice_bridge.py", "--wav", "voice_sample.wav",
                    "--wake", "", "--dry-run"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=60, env=env)
out = r.stdout
print(f"exit={r.returncode}")
keys = ["[WAV]", "[原文]", "[听懂]", "[执行", "[继续听", "[退出]"]
for ln in out.splitlines():
    if any(k in ln for k in keys):
        print(ln)
if r.stderr.strip():
    print("STDERR:", r.stderr[:500])
assert r.returncode == 0, "回归退出码非 0"
assert "[原文]" in out and "[听懂]" in out, "转写/执行链路缺失"
print("=== 回归 PASS ===")
