"""敏感操作确认闸 confirm_gate.py（add-confirm-gate，P2-2，v0.38.0）。

本地规则内核（纯函数，不联网不调模型）：
  - is_sensitive(task_text, action=None, window_title=None, keywords=None) -> (bool, reason)
      任务文本 / 动作串 命中敏感词（删除/清空/格式化/发送/提交/支付/转账/关机/重启/卸载/退出登录…）
      或动作本身是危险动作（shutdown/delete/send…）/ 关闭可能未保存的窗口 → 需要主人确认
  - match_confirm(text) -> 'yes' | 'no' | None
      确认词：确认/继续/好的/可以/执行/同意/确定/ok/yes；拒绝词：取消/算了/不要/停/不行/拒绝/no/cancel
  - configure()：可配额外敏感词 / 自定义确认词表（voice_bridge 从 bridge.toml 与 CLI 注入）

执行器接入由 voice_bridge.Bridge._confirm_ask / confirm_action 完成：
  命中 → 暂停（pre-task 不启动执行器；执行中动作前挂起子进程）→ 播报确认句 → 等主人说确认/取消 → 超时自动取消。
"""
import re

DEFAULT_CONFIRM_TIMEOUT = 8.0
TASK_MAX_CHARS = 40

# 敏感词（任务文本命中任一即需确认）——刻意选具体动词，避免「打开/查看/设置」误报
DANGER_KEYWORDS = (
    # 删除 / 破坏类
    "删除", "删掉", "删了", "清空", "清除", "格式化", "销毁", "粉碎", "彻底删除", "回收站清空",
    # 发送 / 提交 / 交易类
    "发送", "发邮件", "发消息", "发微信", "群发", "回复邮件", "提交", "发布", "上传", "下单",
    "购买", "付款", "支付", "转账", "汇款", "充值", "提现", "打款",
    # 系统电源 / 账户类
    "关机", "重启", "注销", "退出登录", "切换账户", "卸载", "恢复出厂", "重置系统",
    # 关闭未保存 / 强杀
    "关闭文档", "不保存", "强制退出", "结束进程", "杀掉进程", "强制关闭",
    # 密码 / 账号类
    "修改密码", "改密码", "更改密码", "重置密码", "删除账号", "注销账号",
)

# 动作串（执行器动作行 type/click/press…）里的危险动词（仅匹配动作串本身）
ACTION_DANGER_KEYWORDS = (
    "shutdown", "restart", "reboot", "format", "delete", "del ", "remove", "rm -",
    "taskkill", "kill ", "send", "submit", "payment", "transfer", "buy", "uninstall",
)

# 窗口标题线索：标题含这些词 + 关闭类动作 → 视为「关闭可能未保存的窗口」
UNSAVED_TITLE_HINTS = ("未保存", "未另存", "已修改", "unsaved", "modified", "*")
CLOSE_ACTION_HINTS = ("close", "alt+f4", "关闭", "win close", "quit")

CONFIRM_YES_WORDS = ("确认", "确定", "继续", "好的", "好", "可以", "执行", "同意", "允许", "是的", "是",
                     "没错", "对", "没问题", "ok", "okay", "yes", "y", "continue", "confirm", "go")
CONFIRM_NO_WORDS = ("取消", "算了", "不要", "不行", "不确认", "不执行", "不", "别", "停止", "停",
                    "不用", "放弃", "拒绝", "拒绝执行", "no", "n", "cancel", "stop", "abort")

_YES_COMPOUND = ("确认执行", "确认继续", "继续执行", "好的继续", "可以执行", "确定执行", "好的确认",
                 "可以继续", "没问题继续", "确认吧")
_NO_COMPOUND = ("不要执行", "先不要", "别执行", "取消操作", "不执行", "算了不要", "不要继续",
                "取消执行", "先别", "别做了")

_CFG = {"extra_keywords": (), "keywords": None, "yes_words": None, "no_words": None,
        "extra_yes": (), "extra_no": ()}


def configure(keywords=None, extra_keywords=None, yes_words=None, no_words=None,
              extra_yes=None, extra_no=None):
    """运行时配置确认闸词表（None=保持默认/清除覆盖；extra_* 追加）。返回生效配置摘要。"""
    _CFG["keywords"] = tuple(str(x).strip() for x in keywords if str(x).strip()) if keywords is not None else None
    _CFG["extra_keywords"] = tuple(str(x).strip() for x in (extra_keywords or ()) if str(x).strip())
    _CFG["yes_words"] = tuple(str(x).strip() for x in yes_words if str(x).strip()) if yes_words is not None else None
    _CFG["no_words"] = tuple(str(x).strip() for x in no_words if str(x).strip()) if no_words is not None else None
    _CFG["extra_yes"] = tuple(str(x).strip() for x in (extra_yes or ()) if str(x).strip())
    _CFG["extra_no"] = tuple(str(x).strip() for x in (extra_no or ()) if str(x).strip())
    return current_config()


def reset():
    """恢复内置词表（测试用）。"""
    return configure()


def current_config():
    return {"keywords": list(effective_keywords()), "extra_keywords": list(_CFG["extra_keywords"]),
            "yes_words": list(effective_yes()),
            "no_words": list(effective_no())}


def effective_keywords(keywords=None):
    if keywords is not None:
        return tuple(str(x).strip() for x in keywords if str(x).strip())
    if _CFG["keywords"] is not None:
        return tuple(_CFG["keywords"]) + tuple(_CFG["extra_keywords"])
    return tuple(DANGER_KEYWORDS) + tuple(_CFG["extra_keywords"])


def effective_yes(yes_words=None):
    base = tuple(yes_words) if yes_words is not None else tuple(_CFG["yes_words"] or CONFIRM_YES_WORDS)
    return base + tuple(_CFG["extra_yes"])


def effective_no(no_words=None):
    base = tuple(no_words) if no_words is not None else tuple(_CFG["no_words"] or CONFIRM_NO_WORDS)
    return base + tuple(_CFG["extra_no"])


def _norm_text(s):
    return str(s or "").strip().lower()


def is_sensitive(task_text, action=None, window_title=None, keywords=None, action_keywords=None):
    """判断任务/动作是否敏感 → (bool, reason)。纯函数；可传自定义词表覆盖。"""
    text = str(task_text or "")
    low = text.lower()
    for kw in effective_keywords(keywords):
        k = str(kw)
        if k and (k in text or k.lower() in low):
            return True, f"任务含敏感词「{k}」"
    act = str(action or "")
    if act:
        alow = act.lower()
        # 动作串里出现中文敏感词（如 type "删除"）同样算命中
        for kw in effective_keywords(keywords):
            k = str(kw)
            if k and (k in act or k.lower() in alow):
                return True, f"动作含敏感词「{k}」"
        for kw in tuple(action_keywords if action_keywords is not None else ACTION_DANGER_KEYWORDS):
            k = str(kw).lower()
            if k and k in alow:
                return True, f"动作含危险操作「{str(kw).strip()}」"
        wt = str(window_title or "")
        if wt and any(h in wt for h in UNSAVED_TITLE_HINTS) and any(c in alow for c in CLOSE_ACTION_HINTS):
            return True, f"动作可能要关闭未保存的窗口「{wt[:20]}」"
    return False, ""


def _norm_confirm(text):
    s = str(text or "").strip().lower()
    s = re.sub(r"[\s，。！？、,.!?~～…:：;；\"'“”‘’]+", "", s)
    s = re.sub(r"[吧呀啊哦嘛呢啦哈]+$", "", s)
    return s


def _norm_bare(text):
    """只去空白/标点、不剥尾语气词（复合词表用，避免「确认吧」归一化成「确认」误伤覆盖词表）。"""
    s = str(text or "").strip().lower()
    return re.sub(r"[\s，。！？、,.!?~～…:：;；\"'“”‘’]+", "", s)


def match_confirm(text, yes_words=None, no_words=None):
    """确认词判定 → 'yes' | 'no' | None（与确认无关的话返回 None，等待期间应吞掉）。"""
    s = _norm_confirm(text)
    if not s:
        return None
    bare = _norm_bare(text)
    yes = tuple(_norm_confirm(x) for x in effective_yes(yes_words))
    no = tuple(_norm_confirm(x) for x in effective_no(no_words))
    if bare in YES_COMPOUND_SET:
        return "yes"
    if bare in NO_COMPOUND_SET:
        return "no"
    # 否定优先：带「不/别/取消/算了/不要/停/拒绝」且不是确认词的 → no
    if s.startswith(("不", "别", "取消", "算了", "不要", "停", "拒绝")):
        if s in yes:
            return "yes"
        return "no"
    if s in yes:
        return "yes"
    if s in no:
        return "no"
    return None


YES_COMPOUND_SET = frozenset(_norm_bare(x) for x in _YES_COMPOUND)
NO_COMPOUND_SET = frozenset(_norm_bare(x) for x in _NO_COMPOUND)


def short_task(text, limit=TASK_MAX_CHARS):
    s = " ".join(str(text or "").split())
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = TASK_MAX_CHARS
    if limit <= 0:
        return ""
    return s if len(s) <= limit else s[:max(0, limit - 1)] + "…"


def confirm_prompt(task_text, reason, timeout=DEFAULT_CONFIRM_TIMEOUT):
    """播报用确认句：简短、含任务与原因、明确说出两个选择。"""
    return (f"注意，{reason}，要执行「{short_task(task_text, 18)}」吗？"
            f"说确认继续，或说取消，{float(timeout):g}秒不回答自动取消。")
