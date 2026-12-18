"""测试 runner：跑 voice_bridge 子进程，完整捕获 stdout/stderr/exit code 落盘。
用法: python run_test.py <名字> -- <voice_bridge 参数...>
"""
import subprocess, sys, os

name = sys.argv[1]
rest = sys.argv[sys.argv.index("--") + 1:]
env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"
if not env.get("TOKEN_PLAN_API_KEY"):
    print("TOKEN_PLAN_API_KEY missing", file=sys.stderr)
    sys.exit(2)
try:
    r = subprocess.run([sys.executable, "voice_bridge.py"] + rest,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=150, env=env)
    rc, so, se = r.returncode, r.stdout, r.stderr
except subprocess.TimeoutExpired as e:
    rc = "TIMEOUT"
    so = e.stdout if isinstance(e.stdout, str) else (e.stdout or b"").decode("utf-8", "ignore")
    se = e.stderr if isinstance(e.stderr, str) else (e.stderr or b"").decode("utf-8", "ignore")
with open(f"{name}_result.txt", "w", encoding="utf-8") as f:
    f.write(f"exit={rc}\n===== stdout =====\n{so}\n===== stderr =====\n{se}")
print(f"{name} done, exit={rc}")
