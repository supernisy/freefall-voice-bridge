# fast-command Specification

## Purpose
短指令快路径：开/关应用、音量/静音、锁屏、显示桌面、截图 5 类确定短命令由 `fast_cmd.py` 用 Home Assistant
HassIL 句子模板整句匹配（`match`）→ 护栏拦下多步/指代/过长/开放动作 → 本地 `run` 执行（毫秒级，不调
planner、不起 freefall 子进程）；失败/未命中/关闭/`--dry-run`/`--fake-busy` 一律回退原执行器。`--fast-cmd on|off`
（默认 on）与 `bridge.toml fast_cmd` 控制，`fast_commands.toml` 可扩充自定义应用，横幅 `[快路径]` 明示状态。

## Requirements

### Requirement: 短指令模板匹配与护栏（fast_cmd.match）
- MUST：本节条目为强制约束。
- 新增模块 `fast_cmd.py`（纯本地；识别器用 Home Assistant HassIL `hassil` 3.x，Apache-2.0，
  模板语法：`[...]` 可省略组、`(...)` 必选候选、`{槽位}`；中文模板中词元之间不加空格）；对外暴露
  `normalize_text(text)`、`guard_reason(text)`、`match(text, toml_path=None) -> FastMatch | None`、
  `load_apps(toml_path=None)`、`describe()`、`FastMatch`（字段至少 `kind`、`tag`、`text`、`app`、`level`）、
  `GUARD_MAX_CHARS=16`、`FastActionError`；
- `normalize_text`：去首尾空白、把句中/句末标点与收尾语气词（吧/啊/呀/哦/嘛/啦/呗/了）剥掉，
  便于整句模板命中（「打开记事本吧。」→「打开记事本」）；
- `guard_reason` 护栏（命中返回原因串，否则空串）：空文本、去标点后长度 > `GUARD_MAX_CHARS`、
  含多步连接词或开放动作/指代词（至少覆盖：然后/接着/并且/而且/顺便/同时/之后/输入/打字/搜索/
  搜一下/查一下/查下/下载/删除/新建/保存/复制/粘贴/发给/发送/重命名/拖/移动/放大/缩小/最大化/
  那个/这个/刚才/上一/它/继续/网页/页面）→ 不接；
- `match` 流程：`normalize_text` → `guard_reason` 非空返回 None → 用缓存编译的 HassIL `Intents`
  对整句识别（中文文本首试失败且含空格时，去空格再试一次）→ 映射为 `FastMatch.kind`：
  `open_app` / `close_app` / `volume_up` / `volume_down` / `volume_set` / `mute` / `unmute` /
  `lock` / `show_desktop` / `screenshot`；`tag` 为写 `last_actions` 用的短串
  （`launch <exe>`、`close <proc>`、`volume up|down`、`volume <N>%`、`mute`、`unmute`、`lock`、
  `desktop`、`screenshot`）；
- 模板覆盖（必须可命中）：可带请求前缀/语气词/标点；「打开/启动/开/运行 + 应用名」、
  「关闭/关掉/退出/关 + 应用名（仅可关闭应用）」、「(音量|声音) 调大/大一点/加大/大点声/增大/调高」
  与反义下调（可带「把/将」「再」）、「(音量|声音) 调到/调成/设为/设置为 N」（0~100 中文/阿拉伯数字，
  支持「百分之N」）、静音/取消静音、锁屏/锁定屏幕、显示桌面/最小化全部/回到桌面、截图/截屏/截个图；
- 内置应用：记事本 notepad.exe、计算器 calc.exe、画图/画板 mspaint.exe、资源管理器/文件管理器 explorer.exe、
  命令提示符/命令行/终端 cmd.exe、任务管理器 taskmgr.exe；**关闭槽位只含 `close=True` 的应用**
  （资源管理器 `close=False`，说「关闭资源管理器」不命中模板 → 回退 planner）；
- `fast_commands.toml`（与 `fast_cmd.py` 同目录，`FREEFALL_FAST_COMMANDS` 可覆盖路径）：
  `[apps."名称"]`（中文名须加引号，TOML 裸键只认 ASCII）支持 `exe`（必填字符串）、`proc`（默认 exe 文件名）、
  `close`（默认 true）、`aliases`（可选别名列表）；与内置同名则覆盖；文件缺失/解析失败静默回退内置表；
- `hassil` 不可导入时 `match` 恒返回 None（等价未启用，不崩、不阻断语音桥），`describe()` 说明不可用；
- CLI 自检：`python fast_cmd.py "打开记事本"` 只匹配不执行，打印 kind/tag/app。

#### Scenario: 内置与自定义应用可识别
- **WHEN** `match("打开记事本")`、`match("帮我打开计算器吧。")`、`match("关掉画图")`；并以临时 toml
  定义 `[apps."网易云音乐"] exe="C:/x/cloudmusic.exe" aliases=["网易云"]` 后 `match("打开网易云")`
- **THEN** 前三条分别返回 `open_app`（记事本）/`open_app`（计算器）/`close_app`（画图），tag 为
  `launch notepad.exe` / `launch calc.exe` / `close mspaint.exe`；第四条返回 `open_app` 且 app 指向自定义应用

#### Scenario: 音量 / 静音 / 系统动作可识别并带槽位
- **WHEN** `match("音量调到50")`、`match("把音量调到百分之三十")`、`match("音量调大一点")`、`match("静音")`、
  `match("锁屏")`、`match("显示桌面")`、`match("截个图")`
- **THEN** 依次返回 `volume_set(level=50)`、`volume_set(level=30)`、`volume_up`、`mute`、`lock`、
  `show_desktop`、`screenshot`

#### Scenario: 护栏拦截复杂句与误命中
- **WHEN** `match("打开记事本然后输入hello")`、`match("关掉它")`、`match("打开记事本并且搜索天气")`、
  `match("打开记事本")`（但前置 `--fast-cmd off` 时桥不调用）、`match("帮我看看刚才那个文件夹里有什么")`、
  `match("打开")`
- **THEN** 前四条及最后一条全部返回 None（不接，交回 planner）

### Requirement: 本地动作执行（fast_cmd.run，5 类白名单）
- MUST：本节条目为强制约束。
- `run(fm, bridge=None, backend=None, out_dir=None)` → `(rc, tag, detail)`；`backend` 默认为
  `SystemBackend`（Windows 调用封装，便于单测替换），`out_dir` 可覆盖截屏输出目录（默认
  `FREEFALL_FAST_SCREENSHOT_DIR` → `~/Desktop` → `~/Pictures` → home）；成功 `rc=0`；
  失败抛 `FastActionError`（含原因）；
- 开应用：`backend.popen(exe)`（`Popen([exe], stdin/out/err=DEVNULL, close_fds=True, DETACHED_PROCESS)`）
  → tag `launch <exe>`；
- 关应用：`backend.run(["taskkill", "/IM", <proc>, "/F"])`；退出码 0 成功；退出码 128（本来未运行）
  视为成功并在 detail 标注；其它退出码抛 `FastActionError` → tag `close <proc>`；
- 音量：`volume_up`/`volume_down` 读当前标量后 ±0.10（夹在 0~1）；`volume_set` 设为 `level/100`
  （0~100 夹紧）；`mute`/`unmute` 设 `SetMute(1|0)`；音量后端（pycaw/Windows Core Audio）不可用
  抛 `FastActionError`（由桥回退 planner）；
- 锁屏：`user32.LockWorkStation()`（返回 0 → 抛 `FastActionError`）；显示桌面：模拟 `Win+D`
  （按下/抬起成对执行，异常也保证抬起）；截图：`PIL.ImageGrab.grab()` 存 PNG，文件名
  `screenshot-YYYYmmdd-HHMMSS.png`（同秒重复加 `-2`、`-3` 防覆盖），tag `screenshot <basename>`，
  detail 为完整保存路径；开/关/锁屏/显示桌面/截图全部不经过 LLM、不启动 freefall 子进程。

#### Scenario: 五类动作经假后端执行
- **WHEN** 用假后端分别 `run` 打开记事本、关闭画图、`volume_up`、`volume_set(level=150)`、`mute`、
  `lock`、`show_desktop`、`screenshot`（tmp 目录）
- **THEN** 记录到的调用依次为 `popen(["notepad.exe"])`、`taskkill /IM mspaint.exe /F`、音量由 0.50
  设到 0.60、设到 1.0（150 被夹紧为 100%）、`SetMute(1)`、`LockWorkStation()`、Win+D 按下+抬起；
  截图文件在 tmp 目录生成且大小 >0、tag 以 `screenshot screenshot-` 开头、重复调用不覆盖旧文件

#### Scenario: 动作失败抛 FastActionError 供桥回退
- **WHEN** 假后端 `popen` 抛 `FileNotFoundError`，或 `taskkill` 返回非 0/128，或音量接口不可用
- **THEN** `run` 抛 `FastActionError`，不返回 0，不吞异常

### Requirement: 快路径接入编排与回退（voice_bridge）
- MUST：本节条目为强制约束。
- `voice_bridge.py` `_run_task` 在记忆召回/口述记住/环境注入完成、`self.busy=True` 之后进入 `hand` 段：
  仅当 `--fast-cmd on`、`not dry_run`、`not fake_busy` 时调用 `fast_cmd.match(cleaned)`；
  匹配抛异常按未命中处理（打印告警并回退执行器，不影响任务）；
- 命中且 `run` 成功：`rc=0`、`self.last_actions=[tag]`、trace `hand` 段
  `note = "快路径·<tag> (<ms>ms)"`，打印 `[快路径] 命中 <kind>：<原句> → <tag>（<ms>ms）<detail>`；
  后续播报（`任务完成（耗时 …，动作 1 条）`）、落档（工作记忆 + L3/蒸馏队列）、邮箱接力、停止词、
  抢话、声纹门行为不变；
- 命中但 `run` 抛异常/返回非 0：打印 `[快路径] 动作失败(<原因>) → 回退执行器`，`rc` 取
  `self.execute(task_text)`（原执行器），trace `hand` 段 `note = "快路径失败→回退 · 退出码 <rc>"`；
- 未命中 / 关闭 / dry-run / fake-busy：与原链路完全一致（`self.execute(task_text)`，
  `hand.note = "退出码 <rc>"`）；
- 快路径不修改 `executors.py` 契约、不读写记忆库、不跳过任何上游闸门（唤醒/声纹/停止词/邮箱/抢话/热停）。

#### Scenario: 命中快路径不调用 planner 并正常播报落档
- **WHEN** 文字座舱（`--text "电脑，打开记事本"`，`--fast-cmd on`，`--mem off --workmem off --no-log`）
  在测试中注入假匹配与假 `run`（记录调用、写 `last_actions=["launch notepad.exe"]`）且 `execute` 置为
  调用即失败的桩
- **THEN** 输出含 `[快路径] 命中 open_app`，`execute` 未被调用，`last_actions=["launch notepad.exe"]`，
  trace `hand.note` 以 `快路径·launch notepad.exe` 开头，最终播报「任务完成」且 outcome 为任务成功

#### Scenario: 动作失败或抛异常回退原执行器
- **WHEN** 假匹配命中但 `run` 抛 `FastActionError("启动失败")`（或返回非 0），`execute` 桩返回 0
- **THEN** 打印 `[快路径] 动作失败` 与 `→ 回退执行器`，`execute` 被调用一次，任务最终成功，
  trace `hand.note` 为 `快路径失败→回退 · 退出码 0`

#### Scenario: 关闭 / dry-run / fake-busy 不进入快路径
- **WHEN** 分别以 `--fast-cmd off`、`--dry-run`、`--fake-busy 1` 运行同一句「电脑，打开记事本」
- **THEN** `fast_cmd.match` 不被调用（或结果被忽略），走原执行器/假任务路径，行为与 v0.21.0 一致

### Requirement: 快路径配置与横幅
- MUST：本节条目为强制约束。
- CLI `--fast-cmd on|off`（默认 None → `bridge.toml fast_cmd` → 内置默认 `on`）；
  `apply_settings` 写回 `args.fast_cmd`（off/false/0/no/关 → `off`，其余 → `on`），返回值摘要含
  `fast_cmd`；`[配置]` 行输出 `fast_cmd=on|off`；
- `bridge.toml` 含 `fast_cmd = "on"` 与注释（关闭回到全走 planner/freefall）；
- 启动横幅新增 `[快路径]` 行：开启时为 `[快路径] 开：<describe()>（--fast-cmd off 关闭）`；
  关闭时为 `[快路径] 已关闭（--fast-cmd off）：所有指令照旧交执行器/planner`；
- `fast_cmd.describe()` 包含 5 类动作说明（开/关应用、音量/静音、锁屏、显示桌面、截图）；
  hassil 缺失时 describe 说明不可用。

#### Scenario: 配置优先级与非法值回退
- **WHEN** 空 `Namespace` 走 `apply_settings`（无 toml 配置）；toml `{"fast_cmd": "off"}`；命令行
  `--fast-cmd on` + toml off；命令行值非法（`"weird"`）
- **THEN** 依次得 `on`（默认）、`off`、`on`（命令行优先）、`on`（非法回退默认）

#### Scenario: 横幅两态
- **WHEN** 构造 `Bridge` 分别以 `fast_cmd="on"` 与 `"off"` 调 `_print_runtime_banner()`
- **THEN** 输出分别含 `[快路径] 开：` + `describe()` 与 `[快路径] 已关闭（--fast-cmd off）`
