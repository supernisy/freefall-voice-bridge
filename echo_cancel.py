"""回声消除与打断检测（add-realtime-aec，v0.29.0）。

给实时语音对话（realtime_chat.py）加「全双工打断」用的本地音频层：
  电脑正在说话（扬声器还在播 24k 语音）时，主人开口 → 立刻停播 + 取消这一轮回答 + 转到听主人。

为什么需要它：原来 EchoGate 是半双工——回答中/喇叭还在播时麦克风整段丢弃（怕电脑自己的
声音从喇叭回到麦克风被当成主人，自循环）；代价是主人不能在电脑说话时插话，只能等它说完。

这里用纯 numpy 做「能判断『主人在说话而不是喇叭回声』」的最小 AEC：
  1) RefRing        播放参考信号环形缓冲（16k float32）：PcmSpeaker 每播一块就 push；
  2) EchoCanceller  延迟估计（FFT 归一化互相关）+ 时域 NLMS 自适应滤波：学「参考→麦克风」
                    这条回声路径，把麦克风里的喇叭声减掉，输出残差与 ERLE；
  3) BargeInDetector 残差能量/占比 + 连续帧数 + AEC 已收敛 才判打断，避免回声被当成主人；
  4) BargeInAec     把上面拼起来：feed(pcm16@16k) → 判定 dict（barge=True 表示主人在插话）。

没有原生 AEC 库可用（Windows 缺编译链，speexdsp/webrtc-audio-processing 装不上），纯 numpy
实现零外依赖；AEC 没收敛/unlock 时判定器直接不触发，最差退化成原来的半双工行为（不会误打断）。
"""
import math
import threading

import numpy as np

RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = RATE * FRAME_MS // 1000      # 320
EPS = 1e-9


def resample_linear(arr, src_rate, dst_rate):
    """线性插值重采样（float32 1D）。24k 播放块 → 16k 参考信号用。"""
    arr = np.asarray(arr, dtype=np.float32).reshape(-1)
    if src_rate == dst_rate or len(arr) == 0:
        return arr.copy()
    n_out = max(1, int(round(len(arr) * float(dst_rate) / float(src_rate))))
    x = np.linspace(0.0, len(arr) - 1, num=n_out, dtype=np.float32) if n_out > 1 else np.zeros(1, np.float32)
    return np.interp(x, np.arange(len(arr), dtype=np.float32), arr).astype(np.float32)


def pcm16_to_float(data):
    """int16 bytes / array → float32 [-1, 1)。"""
    arr = np.frombuffer(data, dtype="<i2") if isinstance(data, (bytes, bytearray, memoryview)) \
        else np.asarray(data, dtype="<i2").reshape(-1)
    return arr.astype(np.float32) / 32768.0


class RefRing:
    """播放参考信号环形缓冲（线程安全）：PcmSpeaker 线程 push，麦克风/AEC 线程读。

    坐标系：自 reset() 起累计的样本序号（0,1,2,…），get(end, n) 取 [end-n, end)；
    越界（还没写到/已被覆盖）部分补 0。
    """

    def __init__(self, capacity_sec=5.0, rate=RATE):
        self.rate = int(rate)
        self.cap = max(1, int(self.rate * capacity_sec))
        self._buf = np.zeros(self.cap, dtype=np.float32)
        self._total = 0
        self._lock = threading.Lock()

    @property
    def total(self):
        with self._lock:
            return self._total

    def reset(self):
        with self._lock:
            self._buf[:] = 0.0
            self._total = 0

    def push(self, arr):
        arr = np.asarray(arr, dtype=np.float32).reshape(-1)
        n = len(arr)
        if n <= 0:
            return
        with self._lock:
            if n >= self.cap:
                self._buf[:] = arr[-self.cap:]
                self._total += n
                return
            start = self._total % self.cap
            if start + n <= self.cap:
                self._buf[start:start + n] = arr
            else:
                k = self.cap - start
                self._buf[start:] = arr[:k]
                self._buf[:n - k] = arr[k:]
            self._total += n

    def get(self, end, n):
        """返回 [end-n, end) 的样本（float32 副本）；越界部分为 0。"""
        n = int(n)
        out = np.zeros(max(n, 0), dtype=np.float32)
        if n <= 0:
            return out
        with self._lock:
            total = self._total
            cap = self.cap
            buf = self._buf
            end = int(end)
            start = end - n
            lo = max(start, 0, total - cap)
            hi = min(end, total)
            if hi > lo:
                idx = np.arange(lo, hi) % cap
                out[lo - start:hi - start] = buf[idx]
        return out


def _xcorr_valid(a, b):
    """相关 c[k] = sum_n a[n+k] * b[n]（k=0..len(a)-len(b)），FFT 实现。"""
    la, lb = len(a), len(b)
    if la < lb or lb <= 0:
        return np.zeros(0, dtype=np.float32)
    nfft = 1
    need = la + lb - 1
    while nfft < need:
        nfft <<= 1
    A = np.fft.rfft(a.astype(np.float64), nfft)
    B = np.fft.rfft(b.astype(np.float64), nfft)
    c = np.fft.irfft(A * np.conj(B), nfft)[:la - lb + 1]
    return c.astype(np.float32)


class EchoCanceller:
    """时域 NLMS 自适应回声消除器 + 延迟估计。

    feed(mic_f32) 每次喂 20ms(320) 帧麦克风 float32；内部从 ref 取对齐的参考帧，
    NLMS 逐样本更新（taps 默认 64ms），返回残差帧与指标。
    """

    def __init__(self, ref, rate=RATE, frame_ms=FRAME_MS, taps_ms=128, mu=0.55,
                 delay_min_ms=-40.0, delay_max_ms=900.0, warmup_frames=10,
                 lookahead_ms=20.0):
        self.ref = ref
        self.rate = int(rate)
        self.frame = int(self.rate * frame_ms / 1000)
        self.taps = max(32, int(self.rate * taps_ms / 1000))
        self.mu = float(mu)
        self.look = int(self.rate * lookahead_ms / 1000)      # 预留未来样本余量，吸收延迟估计误差
        self.dmin = int(self.rate * delay_min_ms / 1000)      # 允许负：参考写入早于实际出声
        self.dmax = int(self.rate * delay_max_ms / 1000)
        self.warmup_frames = int(warmup_frames)
        self._w = np.zeros(self.taps, dtype=np.float32)
        self._x_hist = np.zeros(self.taps - 1, dtype=np.float32)
        self._hist_len = int(self.rate * 0.128)               # 128ms 麦克风历史做延迟互相关
        self._mic_hist = np.zeros(self._hist_len, dtype=np.float32)
        self._mic_filled = 0
        self._last_ref_total = 0
        self._epoch_active = False
        self._mic_pos = 0
        self._delay = None
        self._lag_score = 0.0
        self._frames = 0
        self._ever_converged = False
        self._good_run = 0
        self._delay_min_pos = int(self.rate * 0.30)   # 等 mic 里攒够回声再估延迟（太早噪声占多数会锁错）
        self._weak_locks = 0
        self.erle_db = 0.0
        self.ratio = 1.0

    # ---- 坐标系 / epoch ----
    def _sync_epoch(self):
        rt = self.ref.total
        if rt == 0:
            # 还没开始播（或刚 reset 完）：不算 epoch，位置停在 0，等 ref 第一块
            if self._epoch_active:
                self._epoch_active = False
            self._mic_pos = 0
            self._last_ref_total = 0
            return False
        if (not self._epoch_active) or rt < self._last_ref_total:
            # 新的一段播放：坐标与状态重新起算（滤波器系数 w 保留，下一段更快收敛）
            self._epoch_active = True
            self._mic_pos = 0
            self._delay = None
            self._lag_score = 0.0
            self._frames = 0
            self._ever_converged = False
            self._good_run = 0
            self._weak_locks = 0
            self._history_reset = True
        self._last_ref_total = rt
        return True

    def _push_mic_hist(self, mic):
        with np.errstate(invalid="ignore"):
            self._mic_hist = np.concatenate([self._mic_hist, mic])[-self._hist_len:].astype(np.float32)
        self._mic_filled = min(self._hist_len, self._mic_filled + len(mic))

    def _estimate_delay(self):
        """在 ref 的搜索窗里找与最近 mic 历史互相关最大的延迟（样本数，正=回声晚到）。

        锁定前全范围搜（约每 4 帧一次）；锁定后只在前值 ±240 样本内局部搜（防跑偏），
        分数不够高就保留原值。
        """
        if self._mic_filled < self._hist_len:
            self._delay = None
            return
        if self._mic_pos < self._delay_min_pos:
            self._delay = None
            return
        W = self._hist_len
        mic_seg = self._mic_hist
        lo = self.dmin if self._delay is None else max(self.dmin, self._delay - 240)
        hi = self.dmax if self._delay is None else min(self.dmax, self._delay + 240)
        if hi <= lo:
            return
        L = (hi - lo) + W
        R = self.ref.get(self._mic_pos - lo, L)
        if float(np.dot(R, R)) <= 1e-6:
            return
        c = _xcorr_valid(R, mic_seg)
        if len(c) == 0:
            return
        j = int(np.argmax(np.abs(c)))
        seg = R[j:j + W]
        denom = math.sqrt(float(np.dot(mic_seg, mic_seg)) * float(np.dot(seg, seg))) + EPS
        score = float(abs(c[j])) / denom
        thresh = 0.30 if self._delay is None else 0.22
        if self._delay is None:
            if score >= thresh:
                self._delay = int(hi - j)
                self._lag_score = score
                self._weak_locks = 0
            else:
                self._lag_score = score
            return
        # 已锁定：不再挪动 delay（±几十样本误差由 lookahead + taps 吸收，频繁挪动反而打断收敛），
        # 只在连续估不准（分数过低）时放开，等下一次全局重搜。
        self._lag_score = score
        if score < thresh:
            self._weak_locks += 1
            if self._weak_locks >= 3:
                self._delay = None
                self._weak_locks = 0
        else:
            self._weak_locks = 0

    def _nlms_frame(self, mic, ref_frame):
        x_full = np.concatenate([self._x_hist, ref_frame])
        w = self._w
        mu = self.mu
        n_samp = len(mic)
        e = np.empty(n_samp, dtype=np.float32)
        taps = self.taps
        for n in range(n_samp):
            xw = x_full[n:n + taps]
            err = float(mic[n]) - float(np.dot(xw, w))
            e[n] = err
            p = float(np.dot(xw, xw)) + 1e-6
            if p > 1e-3:                       # 参考太小不更新，防归一化爆炸
                w += (mu * err / p) * xw
        self._w = w * (1.0 - 1e-5)             # 泄漏一点点防发散
        self._x_hist = x_full[-(taps - 1):].copy()
        return e

    def feed(self, mic_f32):
        """喂一帧 16k float32 麦克风（20ms）。返回 {residual, rms, mic_rms, ratio, erle_db, delay_ms, ...}。"""
        mic = np.asarray(mic_f32, dtype=np.float32).reshape(-1)
        if len(mic) != self.frame:
            # 容错：变长帧按整帧截断/补零（正常不走）
            fixed = np.zeros(self.frame, dtype=np.float32)
            k = min(len(mic), self.frame)
            fixed[:k] = mic[:k]
            mic = fixed
        self._push_mic_hist(mic)
        has_ref = self._sync_epoch()
        if has_ref:
            self._mic_pos += self.frame
        self._frames += 1

        if has_ref and ((self._delay is None and self._frames % 2 == 0)
                        or (self._delay is not None and self._frames % 24 == 0)):
            self._estimate_delay()
        delay = self._delay
        if delay is None:
            ref_frame = np.zeros(self.frame, dtype=np.float32)
            residual = mic.copy()
        else:
            ref_frame = self.ref.get(self._mic_pos - delay + self.look, self.frame)
            if float(np.dot(ref_frame, ref_frame)) <= 1e-8:
                residual = mic.copy()
            else:
                residual = self._nlms_frame(mic, ref_frame)

        mic_e = float(np.dot(mic, mic)) + EPS
        res_e = float(np.dot(residual, residual)) + EPS
        self.ratio = math.sqrt(res_e / mic_e)
        self.erle_db = 10.0 * math.log10(mic_e / res_e)
        if self.ratio < 0.32:
            self._good_run += 1
            if self._good_run >= 5 and self._frames > self.warmup_frames // 2:
                self._ever_converged = True
        else:
            self._good_run = 0
        return {
            "residual": residual,
            "rms": float(np.sqrt(res_e / len(residual))),
            "mic_rms": float(np.sqrt(mic_e / len(mic))),
            "ratio": self.ratio,
            "erle_db": self.erle_db,
            "delay_samples": delay,
            "delay_ms": (None if delay is None else delay * 1000.0 / self.rate),
            "lag_score": self._lag_score,
            "converged": bool(self._ever_converged),
            "frames": self._frames,
        }


class BargeInDetector:
    """双讲打断判定：残差够响 + 残差占麦克风比例够高 + 连续 N 帧 + AEC 已收敛。"""

    def __init__(self, min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10):
        self.min_frames = int(min_frames)
        self.ratio_thr = float(ratio_thr)
        self.abs_thr = float(abs_thr)
        self.warmup_frames = int(warmup_frames)
        self._run = 0
        self._frames = 0
        self.hits = 0
        self.last_ratio = 0.0
        self.last_rms = 0.0

    def reset(self):
        self._run = 0
        self._frames = 0

    def feed(self, res_rms, mic_rms, converged):
        """每个 20ms 帧喂一次；返回 True = 判定主人在插话（打断）。"""
        self._frames += 1
        self.last_rms = float(res_rms)
        self.last_ratio = float(res_rms) / (float(mic_rms) + EPS)
        if not converged or self._frames <= self.warmup_frames:
            self._run = 0
            return False
        ok = res_rms >= self.abs_thr and self.last_ratio >= self.ratio_thr
        self._run = self._run + 1 if ok else 0
        if self._run >= self.min_frames:
            self._run = 0
            self.hits += 1
            return True
        return False


class BargeInAec:
    """AEC + 打断判定一体：host.feed_mic 调 feed(pcm16) 拿结果。"""

    def __init__(self, ref=None, canceller=None, detector=None, **kw):
        self.ref = ref or RefRing()
        self.canceller = canceller or EchoCanceller(self.ref, **kw)
        self.detector = detector or BargeInDetector()
        self.frames = 0
        self.barge_ins = 0
        self.last = None

    def push_ref(self, arr, src_rate=None):
        """参考信号入口（PcmSpeaker.on_ref 直连）：arr float32，src_rate 给定时先重采样到 16k。"""
        arr = np.asarray(arr, dtype=np.float32).reshape(-1)
        if src_rate and int(src_rate) != self.ref.rate:
            arr = resample_linear(arr, int(src_rate), self.ref.rate)
        self.ref.push(arr)

    def feed_pcm16(self, pcm16):
        """喂一帧 16k int16 PCM。返回判定 dict（含 barge 布尔）。"""
        mic = pcm16_to_float(pcm16)
        info = self.canceller.feed(mic)
        barge = self.detector.feed(info["rms"], info["mic_rms"], info["converged"])
        self.frames += 1
        out = dict(info)
        out["barge"] = bool(barge)
        if barge:
            self.barge_ins += 1
        self.last = out
        return out

    def begin_epoch(self):
        """新一轮播放开始（可选调用）：只清判定器，AEC 自己按 ref.total 识别新段。"""
        self.detector.reset()
