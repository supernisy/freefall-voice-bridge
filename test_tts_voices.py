"""add-tts-voice-catalog 单测：音色目录 / 中文别名解析 / 提供方透传 / 试听页 HTML / 接线。离线。"""
import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import tts_providers as tp
import tts_voices as tv
import voice_audition as va

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ---------- 1. 目录完整性 ----------
edge = tv.list_voices("edge")
sapi = tv.list_voices("sapi")
allv = tv.list_voices()
chk(len(edge) == 14 and len(sapi) == 2 and len(allv) == 16,
    f"目录数量 edge=14 sapi=2 全部=16（实际 {len(edge)}/{len(sapi)}/{len(allv)}）")
chk(len({e["id"].lower() for e in allv}) == len(allv), "音色 id 不重复")
chk({e["id"] for e in edge} >= {"zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural", "zh-CN-YunjianNeural",
                               "zh-CN-YunxiNeural", "zh-CN-YunxiaNeural", "zh-CN-YunyangNeural",
                               "zh-CN-liaoning-XiaobeiNeural", "zh-CN-shaanxi-XiaoniNeural"},
    "6 个普通话 + 2 个方言 edge 音色都在")
chk(sum(1 for e in edge if e["id"].startswith("zh-HK")) == 3
    and sum(1 for e in edge if e["id"].startswith("zh-TW")) == 3, "粤语 3 + 台湾国语 3")
chk(all(e["name"] and e["gender"] in ("男", "女") and e["style"] and e["aliases"] for e in allv),
    "每条都有中文名/性别/风格/别名")

# ---------- 2. resolve_voice：别名/中文名/id/大小写/未知透传 ----------
cases = [
    ("云希", "zh-CN-YunxiNeural"), ("晓晓", "zh-CN-XiaoxiaoNeural"),
    ("yunxi", "zh-CN-YunxiNeural"), ("YUNXI", "zh-CN-YunxiNeural"),
    (" 小蓓 ", "zh-CN-liaoning-XiaobeiNeural"), ("东北话", "zh-CN-liaoning-XiaobeiNeural"),
    ("云扬", "zh-CN-YunyangNeural"), ("新闻男声", "zh-CN-YunyangNeural"),
    ("晓佳", "zh-HK-HiuGaaiNeural"), ("云哲", "zh-TW-YunJheNeural"),
    ("云希的声音", "zh-CN-YunxiNeural"), ("晓晓语音", "zh-CN-XiaoxiaoNeural"),
    ("zh-cn-yunxineural", "zh-CN-YunxiNeural"),
    ("zh-TW-YunJheNeural", "zh-TW-YunJheNeural"),
    ("zh-CN-YunxiNeural ", "zh-CN-YunxiNeural"),
    ("慧慧", "Huihui"), ("huihui", "Huihui"), ("慧慧桌面", "Huihui"),
    ("Zira", "Zira"), ("zira", "Zira"), ("英文女声", "Zira"),
]
bad = [(a, tv.resolve_voice(a), b) for a, b in cases if tv.resolve_voice(a) != b]
chk(not bad, f"别名/中文名/id 解析全部正确（错例 {bad[:3]}）")
chk(tv.resolve_voice(None) is None and tv.resolve_voice("") is None and tv.resolve_voice("   ") is None,
    "None/空 → None")
chk(tv.resolve_voice("zh-CN-CustomNeural") == "zh-CN-CustomNeural"
    and tv.resolve_voice("MyVoice") == "MyVoice", "未知 id 原样透传（不挡自定义音色）")
chk(tv.resolve_voice("云希", provider="edge") == "zh-CN-YunxiNeural"
    and tv.resolve_voice("慧慧", provider="sapi") == "Huihui"
    and tv.resolve_voice("云希", provider="auto") == "zh-CN-YunxiNeural",
    "provider 参数可带/可省")
chk(all(tv.resolve_voice(e["name"]) == e["id"] and tv.resolve_voice(e["id"]) == e["id"] for e in allv),
    "每个目录条目用中文名/id 都解析回自己")

# ---------- 3. voice_label / list / format ----------
chk(tv.voice_label("云希") == "云希（zh-CN-YunxiNeural）", "voice_label 中文名+id")
chk(tv.voice_label("Huihui") == "慧慧（Huihui）" and tv.voice_label("Zira") == "Zira",
    "voice_label sapi（同名返回单名）")
chk(tv.voice_label(None) == "默认" and tv.voice_label("zzz") == "zzz", "voice_label 默认/未知")
edge_c = tv.list_voices("edge")
edge_c[0]["name"] = "改名"
chk(tv.list_voices("edge")[0]["name"] != "改名", "list_voices 返回副本，改不动目录")
txt = tv.format_catalog()
chk(all(e["id"] in txt for e in allv) and "云希" in txt and "python voice_audition.py" in txt
    and "--tts-voice" in txt, "format_catalog 含全部 id/中文名与用法")
chk("sapi" not in tv.format_catalog("edge") and "zh-CN-XiaoxiaoNeural" not in tv.format_catalog("sapi"),
    "format_catalog 可按提供方过滤")
chk(tv.format_catalog("unknown") == tv.format_catalog(), "未知 provider 当 all")

# ---------- 4. CLI：--list-voices ----------
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = tp._cli(["--list-voices", "--provider", "edge"])
out = buf.getvalue()
chk(rc == 0 and "云希" in out and "zh-CN-YunxiNeural" in out and "Huihui" not in out,
    "tts_providers --list-voices --provider edge 输出 edge 中文音色")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc2 = tp._cli(["--list-voices"])
chk(rc2 == 0 and "Huihui" in buf.getvalue() and "zh-CN-XiaoxiaoNeural" in buf.getvalue(),
    "--list-voices 默认列全部提供方")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc3 = tp._cli([])
chk(rc3 == 0 and "云希" in buf.getvalue(), "无 --preview 时也打印音色表（引导试听）")

# ---------- 5. TtsAnnouncer / get_announcer 解析别名 ----------
a1 = hx.TtsAnnouncer(provider="edge", voice="云希")
chk(a1.voice == "zh-CN-YunxiNeural", "TtsAnnouncer(voice='云希') 解析为 zh-CN-YunxiNeural")
a2 = hx.get_announcer("tts", provider="edge", voice="晓晓", rate="+10%")
chk(isinstance(a2, hx.TtsAnnouncer) and a2.voice == "zh-CN-XiaoxiaoNeural" and a2.rate == "+10%",
    "get_announcer('tts') 走别名解析")
a3 = hx.TtsAnnouncer(provider="sapi", voice="慧慧")
chk(a3.voice == "Huihui", "sapi 别名 慧慧 → Huihui")
a4 = hx.TtsAnnouncer(provider="auto", voice=None)
chk(a4.voice is None, "未指定音色保持 None（提供方默认）")
a5 = hx.TtsAnnouncer(provider="edge", voice="zh-CN-CustomNeural")
chk(a5.voice == "zh-CN-CustomNeural", "未知 voice id 不改写")
# describe 带中文音色标签（用假链避免真实探测）
a1._chain = []
a1.last_error = "测试占位"
d1 = a1.describe()
chk("zh-CN-YunxiNeural" in d1 or "未就绪" in d1, "describe 不抛异常")

# ---------- 6. 试听页 HTML ----------
entries = [{"entry": edge[3], "file": "zh-CN-YunxiNeural.mp3", "err": ""},
           {"entry": sapi[0], "file": "Huihui.wav", "err": ""},
           {"entry": edge[6], "file": "", "err": "网络超时"}]
page = va.build_html(entries, "/tmp/x", '试听 <句> & "引号"')
chk("<audio controls" in page and "zh-CN-YunxiNeural.mp3" in page and "Huihui.wav" in page,
    "试听页含可播 audio 标签")
chk("--tts-voice 云希" in page and "tts_voice = &quot;云希&quot;" in page, "试听页含复制命令/配置行")
chk("试听 &lt;句&gt; &amp; &quot;引号&quot;" in page, "试听句 HTML 转义")
chk("未生成（网络超时）" in page, "失败音色显示原因不崩")
chk(page.count("<article") == 3 and page.startswith("<!DOCTYPE html>"), "HTML 结构完整")

# ---------- 7. 接线/文档指针 ----------
with open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8") as f:
    vb_src = f.read()
chk("python tts_providers.py --list-voices" in vb_src and "python voice_audition.py" in vb_src,
    "voice_bridge --tts-voice 帮助含查表/试听入口")
with open(os.path.join(HERE, "bridge.toml"), encoding="utf-8") as f:
    toml_src = f.read()
chk('tts_voice = "云希"' in toml_src and "voice_audition.py" in toml_src,
    "bridge.toml 音色注释指向中文名与试听页")
with open(os.path.join(HERE, "tts_providers.py"), encoding="utf-8") as f:
    tp_src = f.read()
chk("tts_voices.resolve_voice" in tp_src, "tts_providers 合成前解析别名")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
