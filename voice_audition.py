"""音色试听页（add-tts-voice-catalog，v0.26.0）：把所有内置中文音色各合成一句，生成可点播的 HTML。

用法：
    python voice_audition.py                 # 生成全部（已有音频跳过；缺的补合成）
    python voice_audition.py --force         # 全部重合成
    python voice_audition.py --text "..."    # 换试听句
    python voice_audition.py --provider edge # 只合成 edge（或 sapi）

产物：voice_samples/index.html（浏览器打开逐个试听；每个音色卡带「--tts-voice 云希」复制行）
      voice_samples/<id>.mp3（edge）/ <id>.wav（sapi）——音频不进仓库（.gitignore）。
"""
import argparse
import asyncio
import html
import os
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import tts_voices

DEFAULT_TEXT = "电脑，记事本已经给你打开了。还要不要再帮你做点别的？"
DEFAULT_OUT = os.path.join(HERE, "voice_samples")


def _synth_edge(text, voice_id, path, rate=None):
    import edge_tts

    async def _run():
        kw = {}
        if rate:
            kw["rate"] = rate
        await edge_tts.Communicate(text, voice_id, **kw).save(path)

    return asyncio.run(asyncio.wait_for(_run(), 25.0))


def _synth_sapi(text, voice_spec, path, rate=None):
    import numpy as np
    import tts_providers as tp

    chain = tp.resolve("sapi")
    if not chain:
        raise RuntimeError(tp.unavailable_reason("sapi") or "SAPI 不可用")
    samples, sr = chain[0].synthesize(text, voice=voice_spec, rate=rate)
    pcm = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm.tobytes())


def build_html(entries, out_dir, text):
    """entries: [{entry, file, status}] → 返回 HTML 字符串。"""
    cards = []
    for item in entries:
        e = item["entry"]
        ok = bool(item.get("file"))
        audio = (f'<audio controls preload="none" src="{html.escape(item["file"])}"></audio>'
                 if ok else f'<div class="miss">未生成（{html.escape(item.get("err", "不可用"))}）</div>')
        cmd = f'--tts-voice {e["name"]}'
        toml = f'tts_voice = "{e["name"]}"'
        tag = "在线·edge" if e["provider"] == "edge" else "离线·SAPI"
        cards.append(f"""
    <article class="card" data-provider="{e['provider']}">
      <div class="head"><span class="name">{html.escape(e['name'])}</span>
        <span class="badge {e['provider']}">{tag}</span>
        <span class="gender">{html.escape(e['gender'])}</span></div>
      <div class="id">{html.escape(e['id'])}</div>
      <div class="style">{html.escape(e['style'])}</div>
      {audio}
      <div class="use"><code>{html.escape(cmd)}</code>
        <button type="button" onclick="navigator.clipboard&&navigator.clipboard.writeText('{html.escape(cmd)}')">复制命令</button></div>
      <div class="use"><code>{html.escape(toml)}</code>
        <button type="button" onclick="navigator.clipboard&&navigator.clipboard.writeText('{html.escape(toml)}')">复制配置</button></div>
    </article>""")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>freefall 语音桥 · 音色试听</title>
<style>
  :root {{ color-scheme: light dark; --bg:#f6f7f9; --fg:#1c1f24; --card:#fff; --sub:#5a6270;
           --line:#e3e6eb; --accent:#2563eb; --ok:#15803d; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --bg:#14171c; --fg:#e8ebf0; --card:#1d2129; --sub:#9aa3b2; --line:#2c3340; --accent:#60a5fa; --ok:#4ade80; }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:28px 20px 48px; background:var(--bg); color:var(--fg);
         font:15px/1.55 "Microsoft YaHei UI","Microsoft YaHei",system-ui,sans-serif; }}
  header {{ max-width:1040px; margin:0 auto 18px; }}
  h1 {{ font-size:21px; margin:0 0 6px; }}
  p.lead {{ color:var(--sub); margin:0; }}
  .sample {{ max-width:1040px; margin:0 auto 16px; padding:10px 14px; background:var(--card);
             border:1px solid var(--line); border-radius:10px; color:var(--sub); }}
  .grid {{ max-width:1040px; margin:0 auto; display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:14px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 15px; }}
  .head {{ display:flex; align-items:center; gap:8px; }}
  .name {{ font-size:17px; font-weight:700; }}
  .badge {{ font-size:11px; padding:2px 7px; border-radius:999px; border:1px solid var(--line); color:var(--sub); }}
  .badge.edge {{ color:var(--accent); border-color:currentColor; }}
  .badge.sapi {{ color:var(--ok); border-color:currentColor; }}
  .gender {{ margin-left:auto; color:var(--sub); font-size:12px; }}
  .id {{ font-family:Consolas,ui-monospace,monospace; font-size:12px; color:var(--sub); margin:4px 0; word-break:break-all; }}
  .style {{ font-size:13px; margin-bottom:8px; }}
  audio {{ width:100%; height:36px; margin:4px 0 8px; }}
  .use {{ display:flex; align-items:center; gap:6px; margin-top:5px; }}
  .use code {{ flex:1; font-family:Consolas,ui-monospace,monospace; font-size:11.5px; background:rgba(127,127,127,.12);
              padding:4px 7px; border-radius:6px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  .use button {{ font-size:11.5px; padding:4px 8px; border-radius:6px; border:1px solid var(--line);
                background:transparent; color:var(--fg); cursor:pointer; }}
  .use button:hover {{ border-color:var(--accent); color:var(--accent); }}
  .miss {{ font-size:12px; color:#b45309; margin:6px 0; }}
  footer {{ max-width:1040px; margin:18px auto 0; color:var(--sub); font-size:12.5px; }}
</style>
</head>
<body>
<header>
  <h1>音色试听 · freefall 语音桥</h1>
  <p class="lead">点开每个播放器听一句，再把喜欢的「--tts-voice 名字」写进启动命令或 <code>bridge.toml</code>。共 {len(entries)} 个音色。</p>
</header>
<div class="sample">试听句：{html.escape(text)}</div>
<section class="grid">{''.join(cards)}
</section>
<footer>
  edge 音色需要联网（免费无 key）；SAPI 是 Windows 本机离线语音。<br>
  命令行：<code>python voice_bridge.py --announce tts --tts-provider edge --tts-voice 云希</code>　
  或 <code>python tts_providers.py --preview 云希</code>
</footer>
</body>
</html>
"""


def run(out_dir=DEFAULT_OUT, text=DEFAULT_TEXT, provider="all", force=False, rate=None, log=print):
    os.makedirs(out_dir, exist_ok=True)
    entries = tts_voices.list_voices(provider if provider in ("edge", "sapi") else None)
    results = []
    for e in entries:
        ext = "mp3" if e["provider"] == "edge" else "wav"
        fname = f'{e["id"]}.{ext}'
        fpath = os.path.join(out_dir, fname)
        err = ""
        if force or not (os.path.exists(fpath) and os.path.getsize(fpath) > 512):
            try:
                use_text = text
                if e["provider"] == "sapi" and e["id"] == "Zira" and text == DEFAULT_TEXT:
                    use_text = "Hi, I am Zira, an offline English voice on Windows."
                if e["provider"] == "edge":
                    _synth_edge(use_text, e["id"], fpath, rate)
                else:
                    _synth_sapi(use_text, e["id"], fpath, rate)
                log(f"  [合成] {e['name']} ({e['id']}) → {fname}")
            except Exception as ex:
                err = f"{type(ex).__name__}: {str(ex)[:80]}"
                log(f"  [失败] {e['name']} ({e['id']}): {err}")
        else:
            log(f"  [已有] {e['name']} ({e['id']})")
        ok = os.path.exists(fpath) and os.path.getsize(fpath) > 512
        results.append({"entry": e, "file": fname if ok else "", "err": err})
    page = build_html(results, out_dir, text)
    idx = os.path.join(out_dir, "index.html")
    with open(idx, "w", encoding="utf-8") as f:
        f.write(page)
    ok_n = sum(1 for r in results if r["file"])
    log(f"[试听页] {idx}（{ok_n}/{len(results)} 个音色可播）")
    return idx, results


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成音色试听页（voice_samples/index.html）")
    ap.add_argument("--text", default=DEFAULT_TEXT, help="试听句")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出目录（默认 ./voice_samples）")
    ap.add_argument("--provider", choices=("all", "edge", "sapi"), default="all")
    ap.add_argument("--rate", default=None, help="语速，如 +0%%（默认原速）")
    ap.add_argument("--force", action="store_true", help="已有音频也重新合成")
    args = ap.parse_args(argv)
    idx, results = run(args.out, args.text, args.provider, args.force, args.rate)
    ok_n = sum(1 for r in results if r["file"])
    print(f"AUDITION_OK {idx} {ok_n}/{len(results)}")
    return 0 if ok_n else 1


if __name__ == "__main__":
    sys.exit(main())
