"""下载本地 KWS 模型（sherpa-onnx 中文 zipformer KWS，约 32MB）。

用法：python get_kws_model.py [--mirror URL前缀]
落点：models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/
"""
import argparse, os, shutil, sys, tarfile, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
REL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
       + NAME + ".tar.bz2")
MIRRORS = ["", "https://gh-proxy.com/", "https://ghfast.top/"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", default=os.path.join(HERE, "models"))
    a = ap.parse_args()
    dst = os.path.join(a.model_dir, NAME)
    if os.path.isfile(os.path.join(dst, "tokens.txt")):
        print(f"[KWS模型] 已存在: {dst}")
        return 0
    os.makedirs(a.model_dir, exist_ok=True)
    tgz = os.path.join(a.model_dir, NAME + ".tar.bz2")
    for pre in MIRRORS:
        url = pre + REL
        print(f"[KWS模型] 下载中: {url}", flush=True)
        try:
            with urllib.request.urlopen(url, timeout=60) as r, open(tgz, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                while True:
                    b = r.read(1 << 16)
                    if not b:
                        break
                    f.write(b)
                    got += len(b)
                    if total:
                        print(f"\r  {got/1048576:.1f}/{total/1048576:.1f} MB", end="", flush=True)
            print()
            with tarfile.open(tgz, "r:bz2") as t:
                t.extractall(a.model_dir)
            os.remove(tgz)
            print(f"[KWS模型] 就绪: {dst}", flush=True)
            return 0
        except Exception as e:
            print(f"\n  失败({type(e).__name__}: {e})，换下一个镜像…", flush=True)
    print("[KWS模型] 全部镜像失败，请手动下载解压到 models/", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
