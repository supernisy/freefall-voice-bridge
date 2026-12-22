"""TTS 音色目录（add-tts-voice-catalog，v0.26.0）——不用记长串 voice id，说中文名就能选。

  - 内置目录：edge 在线神经语音 14 个中文音色（普通话 6 + 东北/陕西方言 2 + 粤语 3 + 台湾国语 3）
    + Windows 离线 SAPI 本机 2 个音色（慧慧 Huihui 中文 / Zira 英文）
  - resolve_voice(spec)：别名/中文名/voice id（大小写不敏感）→ 规范 id；未知原样返回（不挡自定义音色）
  - list_voices(provider) / format_catalog(provider)：给命令行 --list-voices 与浏览器试听页用
  - voice_label(spec)：给人看的「云希（zh-CN-YunxiNeural）」

优先级不变：命令行 --tts-voice > bridge.toml tts_voice > 提供方默认（edge 默认晓晓 / sapi 默认慧慧）。
"""
from collections import OrderedDict

DEFAULT_EDGE_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_SAPI_VOICE = "Huihui"


def _v(vid, name, gender, style, provider="edge", aliases=()):
    return {"id": vid, "name": name, "gender": gender, "style": style,
            "provider": provider, "aliases": tuple(aliases)}


CATALOG = [
    # ---- edge：云端神经语音（免费无 key，需联网）----
    _v("zh-CN-XiaoxiaoNeural", "晓晓", "女", "普通话·温暖自然", "edge",
       ("xiaoxiao", "晓晓", "温暖女声")),
    _v("zh-CN-XiaoyiNeural", "晓伊", "女", "普通话·活泼俏皮", "edge",
       ("xiaoyi", "晓伊", "活泼女声")),
    _v("zh-CN-YunjianNeural", "云健", "男", "普通话·激情有力", "edge",
       ("yunjian", "云健", "激情男声")),
    _v("zh-CN-YunxiNeural", "云希", "男", "普通话·阳光活力", "edge",
       ("yunxi", "云希", "阳光男声")),
    _v("zh-CN-YunxiaNeural", "云夏", "男", "普通话·可爱萌系", "edge",
       ("yunxia", "云夏", "可爱男声")),
    _v("zh-CN-YunyangNeural", "云扬", "男", "普通话·新闻稳重", "edge",
       ("yunyang", "云扬", "新闻男声", "稳重男声")),
    _v("zh-CN-liaoning-XiaobeiNeural", "小蓓", "女", "东北话·幽默亲切", "edge",
       ("xiaobei", "小蓓", "东北话", "东北女声")),
    _v("zh-CN-shaanxi-XiaoniNeural", "小妮", "女", "陕西话·明亮爽朗", "edge",
       ("xiaoni", "小妮", "陕西话", "陕西女声")),
    _v("zh-HK-HiuGaaiNeural", "晓佳", "女", "粤语·亲切", "edge",
       ("hiugaai", "晓佳", "粤语女声")),
    _v("zh-HK-HiuMaanNeural", "晓曼", "女", "粤语·亲切", "edge",
       ("hiumaan", "晓曼")),
    _v("zh-HK-WanLungNeural", "云龙", "男", "粤语·亲切", "edge",
       ("wanlung", "云龙", "粤语男声")),
    _v("zh-TW-HsiaoChenNeural", "晓臻", "女", "台湾国语·亲切", "edge",
       ("hsiaochen", "晓臻", "台湾女声")),
    _v("zh-TW-HsiaoYuNeural", "晓雨", "女", "台湾国语·亲切", "edge",
       ("hsiaoyu", "晓雨")),
    _v("zh-TW-YunJheNeural", "云哲", "男", "台湾国语·亲切", "edge",
       ("yunjhe", "云哲", "台湾男声")),
    # ---- sapi：Windows 本机离线语音（无网络/key；voice 传描述子串匹配）----
    _v("Huihui", "慧慧", "女", "Windows 离线·简体中文", "sapi",
       ("huihui", "慧慧", "慧慧桌面")),
    _v("Zira", "Zira", "女", "Windows 离线·英文", "sapi",
       ("zira", "英文女声")),
]

_BY_ID = OrderedDict((e["id"].lower(), e) for e in CATALOG)

# 别名索引：全部小写；冲突时以先出现的为准
_ALIAS = {}
for _e in CATALOG:
    for _k in (_e["id"], _e["name"], *_e["aliases"]):
        _k = str(_k).strip().lower()
        if _k:
            _ALIAS.setdefault(_k, _e["id"])
    # 常见口语后缀：「云希的声音」「晓晓语音」
    _ALIAS.setdefault((_e["name"] + "的声音").lower(), _e["id"])
    _ALIAS.setdefault((_e["name"] + "语音").lower(), _e["id"])
    _ALIAS.setdefault((_e["name"] + "声线").lower(), _e["id"])


def resolve_voice(spec, provider=None):
    """把音色名解析成规范 voice id；None/空 → None；未知原样返回（兼容自定义 id/子串）。

    provider 只用于优先匹配该提供方的条目（同名时），不限制跨提供方查找。
    """
    if spec is None:
        return None
    s = str(spec).strip()
    if not s:
        return None
    low = s.lower()
    # 1) 直接命中别名表（先按 provider 过滤的同名条目优先）
    if provider:
        p = str(provider).strip().lower()
        if p not in ("", "auto", "all"):
            for e in CATALOG:
                if e["provider"] != p:
                    continue
                keys = {e["id"].lower(), e["name"].lower(), *(a.lower() for a in e["aliases"])}
                if low in keys:
                    return e["id"]
    if low in _ALIAS:
        return _ALIAS[low]
    # 2) 去空格再试（「云 希」「zh-CN-YunxiNeural 」）
    compact = low.replace(" ", "")
    if compact in _ALIAS:
        return _ALIAS[compact]
    return s


def entry_of(spec):
    """找到某音色对应的目录条目（dict）或 None。"""
    if spec is None:
        return None
    rid = resolve_voice(spec)
    if rid is None:
        return None
    return _BY_ID.get(str(rid).strip().lower())


def voice_label(spec):
    """给人看的音色标签：「云希（zh-CN-YunxiNeural）」；未知原样返回。"""
    if spec is None or not str(spec).strip():
        return "默认"
    e = entry_of(spec)
    if e is None:
        return str(spec).strip()
    if e["id"].lower() == e["name"].lower():
        return e["id"]
    return f'{e["name"]}（{e["id"]}）'


def list_voices(provider=None):
    """返回目录条目列表；provider=edge/sapi 过滤，None/all/auto 返回全部。"""
    p = str(provider or "").strip().lower()
    if p not in ("edge", "sapi"):
        p = ""
    items = [e for e in CATALOG if p in ("", "all", "auto") or e["provider"] == p]
    return [dict(e, aliases=tuple(e["aliases"])) for e in items]


def format_catalog(provider=None):
    """命令行/试听页用的音色表（文本）。"""
    items = list_voices(provider)
    if not items:
        return "（没有匹配的音色）"
    lines = []
    for p in ("edge", "sapi"):
        group = [e for e in items if e["provider"] == p]
        if not group:
            continue
        title = "edge（在线神经语音，免费无 key，需联网）" if p == "edge" \
            else "sapi（Windows 离线语音，无网络可用）"
        lines.append(f"{title}：")
        for e in group:
            alias = "、".join([e["name"], *[a for a in e["aliases"][:2] if a.lower() != e["name"].lower()]])
            lines.append(f"  {e['name']}  {e['id']}  {e['gender']}  {e['style']}  例：--tts-voice {e['name']}")
    lines.append("用法：--tts-voice 云希  或  bridge.toml  tts_voice = \"云希\"（不区分大小写；未知 id 原样透传）")
    lines.append("试听：python voice_audition.py  → 打开 voice_samples/index.html 逐个点播")
    return "\n".join(lines)


__all__ = ["DEFAULT_EDGE_VOICE", "DEFAULT_SAPI_VOICE", "CATALOG", "resolve_voice",
           "entry_of", "voice_label", "list_voices", "format_catalog"]
