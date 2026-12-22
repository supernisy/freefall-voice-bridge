"""播报 TTS 通道契约（add-tts-announcer，v0.14.0）——把「[播报] 说出口」抽成可插拔的 TTS 提供方。

契约（与 asr_providers.py / executors.py 同风格）：
  - TtsProvider: name / available() -> (ok, why) / describe() / synthesize(text, voice, rate)
      synthesize 返回 (samples float32 mono ndarray, sample_rate int)；失败抛 RuntimeError
  - 注册表：register(provider_cls) / unregister(name) / provider_names() / resolve(name)
      resolve("auto") → 按偏好顺序返回可用提供方实例链（edge → sapi），播报器逐个尝试失败降级
      显式名（edge / sapi）→ 只用该提供方（不可用则空链，播报退回纯文字）
  - 内置：
      edge（默认云端）：edge-tts 在线神经语音（默认 zh-CN-XiaoxiaoNeural），mp3 → soundfile 解码
      sapi（离线保底）：Windows SAPI 桌面语音（Microsoft Huihui 中文），无网络也能说
  - play_clip(samples, sr, stop_event=None)：经 sounddevice 阻塞播放（播完或被 stop_event
      热停打断才返回；返回实际播出的秒数）；stop_playback() 设备侧兜底停播

新增 TTS 只需继承 TtsProvider + register(MyProvider)，再用 --tts-provider <name> 选（或写进 auto 顺序）。
"""
import os
import sys

import tts_voices

DEFAULT_TTS_PROVIDER = "auto"
DEFAULT_EDGE_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_TTS_RATE = "+0%"
PREFERRED_ORDER = ("edge", "sapi")   # auto 链的偏好顺序：先在线好音质，失败/离线降级 SAPI


def normalize_rate(rate):
    """语速归一化成 edge 语法 '+10%'；None/空/非法 → None。接受 '+10%'/'10'/'-5%'。"""
    if rate is None:
        return None
    s = str(rate).strip()
    if not s:
        return None
    try:
        pct = int(s[:-1]) if s.endswith("%") else int(float(s))
    except ValueError:
        return None
    pct = max(-90, min(200, pct))
    return f"{pct:+d}%"


def _run_coro(coro, timeout=15.0):
    """在当前无事件循环的线程里跑协程；若已在运行循环（少见）则丢独立线程。"""
    import asyncio
    import concurrent.futures
    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    if not running:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(asyncio.wait_for(coro, timeout))
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    def _in_thread():
        return asyncio.run(asyncio.wait_for(coro, timeout))

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(_in_thread).result(timeout + 3.0)


class TtsProvider:
    """TTS 提供方基类。"""
    name = "base"

    def available(self):
        return False, "未实现"

    def describe(self):
        return self.name

    def synthesize(self, text, voice=None, rate=None):
        raise RuntimeError("未实现")


PROVIDERS = {}


def register(cls):
    """注册 TTS 提供方类（需 name 属性与 synthesize 方法）。"""
    PROVIDERS[cls.name] = cls
    return cls


def unregister(name):
    PROVIDERS.pop(str(name or "").strip().lower(), None)


def provider_names():
    """可选提供方名（含 auto）。"""
    return (DEFAULT_TTS_PROVIDER,) + tuple(PROVIDERS.keys())


def available_providers():
    """当前可用的内置/已注册提供方名（按偏好顺序）。"""
    order = list(PREFERRED_ORDER) + [k for k in PROVIDERS if k not in PREFERRED_ORDER]
    out = []
    for n in order:
        cls = PROVIDERS.get(n)
        if cls is None:
            continue
        try:
            ok, _ = cls().available()
        except Exception:
            ok = False
        if ok:
            out.append(n)
    return out


def unavailable_reason(name):
    """提供方不可用的原因（用于播报降级提示）；可用返回空串。"""
    key = str(name or "").strip().lower()
    cls = PROVIDERS.get(key)
    if cls is None:
        return f"未注册的 TTS 提供方 {name}"
    try:
        ok, why = cls().available()
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    return "" if ok else (why or "不可用")


def resolve(name=DEFAULT_TTS_PROVIDER):
    """返回按顺序尝试的提供方实例列表（auto=可用链；显式名=该提供方或空）。"""
    key = str(name or DEFAULT_TTS_PROVIDER).strip().lower()
    if key in ("", DEFAULT_TTS_PROVIDER):
        chain = []
        for n in available_providers():
            cls = PROVIDERS.get(n)
            if cls is None:
                continue
            try:
                chain.append(cls())
            except Exception:
                continue
        return chain
    cls = PROVIDERS.get(key)
    if cls is None:
        return []
    try:
        inst = cls()
        ok, _ = inst.available()
    except Exception:
        return []
    return [inst] if ok else []


def _com_init():
    try:
        import pythoncom
        pythoncom.CoInitialize()
        return True
    except Exception:
        return False


def _com_uninit(ok):
    if not ok:
        return
    try:
        import pythoncom
        pythoncom.CoUninitialize()
    except Exception:
        pass


@register
class EdgeTtsProvider(TtsProvider):
    """云端神经语音（edge-tts，免费无 key，需要网络）。"""
    name = "edge"

    def available(self):
        try:
            import importlib.util
            if importlib.util.find_spec("edge_tts") is None:
                return False, "未安装 edge-tts（pip install edge-tts）"
            if importlib.util.find_spec("soundfile") is None:
                return False, "未安装 soundfile（mp3 解码需要）"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
        return True, "在线神经语音（edge-tts）"

    def describe(self):
        return f"edge（在线神经语音，音色 {tts_voices.voice_label(tts_voices.DEFAULT_EDGE_VOICE)}，共 {len(tts_voices.list_voices('edge'))} 个中文音色）"

    def synthesize(self, text, voice=None, rate=None):
        import tempfile
        text = str(text or "").strip()
        if not text:
            raise RuntimeError("空文本")
        v = tts_voices.resolve_voice(voice) or DEFAULT_EDGE_VOICE
        r = normalize_rate(rate) or DEFAULT_TTS_RATE
        fd, path = tempfile.mkstemp(prefix="fftts-", suffix=".mp3")
        os.close(fd)
        try:
            async def _run():
                import edge_tts
                await edge_tts.Communicate(text, v, rate=r).save(path)
            _run_coro(_run(), 15.0)
            import numpy as np
            import soundfile as sf
            data, sr = sf.read(path, dtype="float32")
            if getattr(data, "ndim", 1) > 1:
                data = data.mean(axis=1)
            data = np.ascontiguousarray(data, dtype=np.float32)
            if len(data) == 0:
                raise RuntimeError("合成结果为空")
            return data, int(sr)
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(f"edge-tts 合成失败: {type(e).__name__}: {e}")
        finally:
            try:
                os.remove(path)
            except OSError:
                pass


@register
class SapiTtsProvider(TtsProvider):
    """Windows 离线 SAPI 桌面语音（Microsoft Huihui 中文 / Zira 英文，无网络可用）。"""
    name = "sapi"

    def _dispatch(self):
        import win32com.client
        return win32com.client.Dispatch("SAPI.SpVoice")

    def _voices(self, sp=None):
        sp = sp or self._dispatch()
        vs = sp.GetVoices()
        return [vs.Item(i) for i in range(vs.Count)]

    def _pick_voice(self, voices, wanted=None):
        if wanted:
            w = str(wanted).strip().lower()
            for v in voices:
                if w in v.GetDescription().lower():
                    return v
        for v in voices:
            d = v.GetDescription().lower()
            if "chinese" in d or "huihui" in d or "yaoyao" in d or "中文" in d:
                return v
        return voices[0]

    def available(self):
        if sys.platform != "win32":
            return False, "仅 Windows 可用"
        com = _com_init()
        try:
            try:
                import win32com.client  # noqa: F401
            except Exception:
                return False, "未安装 pywin32（win32com）"
            try:
                voices = self._voices()
            except Exception as e:
                return False, f"SAPI 不可用: {type(e).__name__}: {e}"
            if not voices:
                return False, "系统没有安装 SAPI 语音"
            return True, f"Windows 离线语音（{self._pick_voice(voices).GetDescription()}）"
        finally:
            _com_uninit(com)

    def describe(self):
        return "sapi（Windows 离线语音，默认中文慧慧 Huihui；可换 Zira）"

    def synthesize(self, text, voice=None, rate=None):
        import tempfile
        import wave
        text = str(text or "").strip()
        if not text:
            raise RuntimeError("空文本")
        com = _com_init()
        fd, path = tempfile.mkstemp(prefix="fftts-", suffix=".wav")
        os.close(fd)
        try:
            from xml.sax.saxutils import escape
            sp = self._dispatch()
            sp.Voice = self._pick_voice(self._voices(sp), tts_voices.resolve_voice(voice))
            r = normalize_rate(rate)
            if r:
                pct = int(r[:-1])
                sp.Rate = max(-10, min(10, int(round(pct / 10.0))))
            fs = _com_dispatch_file_stream()
            # SSFMCreateForWrite = 3；DoEvents=False
            fs.Open(path, 3, False)
            sp.AudioOutputStream = fs
            try:
                sp.Speak(escape(text))
            finally:
                fs.Close()
            with wave.open(path, "rb") as wf:
                ch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                n = wf.getnframes()
                raw = wf.readframes(n)
            if sw != 2:
                raise RuntimeError(f"不支持的 SAPI 位深 {sw * 8}bit")
            import numpy as np
            data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            if ch > 1:
                data = data.reshape(-1, ch).mean(axis=1)
            data = np.ascontiguousarray(data, dtype=np.float32)
            if len(data) == 0:
                raise RuntimeError("合成结果为空")
            return data, int(sr)
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(f"SAPI 合成失败: {type(e).__name__}: {e}")
        finally:
            _com_uninit(com)
            try:
                os.remove(path)
            except OSError:
                pass


def _com_dispatch_file_stream():
    import win32com.client
    return win32com.client.Dispatch("SAPI.SpFileStream")


def play_clip(samples, sr, stop_event=None, block_sec=0.06):
    """阻塞播放 float32 单声道音频，播完或被热停（stop_event 置位）即返回实际播出时长秒。

    stop_event=None 走 sd.play+sd.wait（整段一次，不可中途掐断）；
    传入 threading.Event 时改用分块 OutputStream（约 60ms 一块，写前查事件），
    热停延迟 ≈ 1 块 + 设备缓冲（约 0.1~0.25s）。设备/依赖异常抛 RuntimeError。
    """
    if samples is None or len(samples) == 0:
        return 0.0
    try:
        import sounddevice as sd
    except Exception as e:
        raise RuntimeError(f"未安装 sounddevice: {type(e).__name__}: {e}")
    sr = int(sr)
    if stop_event is None:
        try:
            sd.play(samples, sr)
            sd.wait()
        except Exception as e:
            raise RuntimeError(f"音频播放失败: {type(e).__name__}: {e}")
        return len(samples) / float(sr)
    import numpy as np
    n = len(samples)
    block = max(1, int(sr * float(block_sec)))
    pos = 0
    try:
        with sd.OutputStream(samplerate=sr, channels=1, dtype="float32", latency="low") as st:
            while pos < n and not stop_event.is_set():
                chunk = np.ascontiguousarray(samples[pos:pos + block], dtype="float32")
                st.write(chunk)
                pos += len(chunk)
    except Exception as e:
        raise RuntimeError(f"音频播放失败: {type(e).__name__}: {e}")
    return pos / float(sr)


def stop_playback():
    """设备侧兜底立即停播（sounddevice 遗留的 sd.play 句柄）；不抛异常。"""
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:
        pass


def _cli(argv=None):
    """命令行小工具：--list-voices 看全部音色；--preview 云希 直接试听一句。"""
    import argparse
    ap = argparse.ArgumentParser(description="TTS 音色目录 / 试听（add-tts-voice-catalog）")
    ap.add_argument("--list-voices", action="store_true", help="列出可选音色（中文名 / id / 风格 / 示例）")
    ap.add_argument("--provider", default="all", help="列出/试听时限定提供方：all | edge | sapi")
    ap.add_argument("--preview", metavar="音色", default=None,
                    help="合成并播放一句试听（接受 云希/晓晓/云扬… 或完整 voice id）")
    ap.add_argument("--text", default="你好，我是你的电脑管家。记事本已经给你打开了，还有别的需要吗？")
    ap.add_argument("--rate", default=None, help="语速，如 +10%% / -5%%")
    args = ap.parse_args(argv)
    if args.list_voices or not args.preview:
        print(tts_voices.format_catalog(args.provider))
        return 0
    voice = tts_voices.resolve_voice(args.preview)
    entry = tts_voices.entry_of(voice)
    prov_name = "sapi" if (entry and entry.get("provider") == "sapi") else "edge"
    chain = resolve(prov_name) or resolve("auto")
    if not chain:
        print(f"没有可用的 TTS 提供方（{unavailable_reason(prov_name) or '请检查 edge-tts / soundfile / SAPI'}）")
        return 1
    last_err = ""
    for prov in chain:
        try:
            samples, sr = prov.synthesize(args.text, voice=voice, rate=args.rate)
            print(f"[试听] 提供方={getattr(prov, 'name', '?')} 音色={tts_voices.voice_label(voice)} 时长={len(samples)/float(sr):.2f}s")
            play_clip(samples, sr)
            return 0
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
    print(f"[试听] 合成失败：{last_err}")
    return 1


if __name__ == "__main__":
    sys.exit(_cli())
