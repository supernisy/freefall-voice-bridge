# 提案：短指令快路径（add-fast-command-path · v0.22.0）

## Why
用户可以接受的体验排序里，短指令快路径是下一个要做的（2026-12-21 批准：先做短指令快路径，再做
②声纹重注册、④主人画像 L1 常驻）。

现在每一句任务——哪怕只是「打开记事本」「静音」——都要：启动 freefall Python 子进程 → 把任务文本
（含记忆/上下文）送给 qwen3.8-flash planner → 多轮模型调用生成按键动作 → 截图核对。实测编排账单
执行段 5.6s / 8.1s / 11.1s（长任务 18.7s / 31.4s），整轮 12.5s~25.6s；这些短命令本身是确定的
本地动作，不需要模型每句重新「想」。

用户要求：关键字/枚举不手写，优先用业界开源的成熟实现取所需部分（同 v0.21.0 借 voice-ctl /
LiveKit）。句子模板识别借 **Home Assistant 的 HassIL**（Apache-2.0，`hassil 3.13.1`，已装进 venv312）：
中文整句模板（可选词 `[请|帮我]`、候选 `(音量|声音)`、槽位 `{app}`/`{level}`、中文数词 五十/一百）。

## What Changes（v0.22.0 首批：5 类动作）
- 新增 `fast_cmd.py`（纯本地、可注入后端）：
  - `normalize_text`：去标点/收尾语气词（吧/啊/呀/了…）与首尾空白；
  - `guard_reason`：先过护栏——空、>16 字、含多步/开放动词/指代（然后/接着/并且/顺便/同时/之后/输入/
    打字/搜索/查一下/下载/删除/保存/复制/粘贴/发给/移动/放大/缩小/最大化/那个/这个/刚才/它/继续…）
    一律不接，交回 planner；
  - `match(text, toml_path=None) -> FastMatch | None`：用 HassIL 编译 `Intents` 做整句模板匹配，
    给出 `kind`（open_app / close_app / volume_up / volume_down / volume_set / mute / unmute /
    lock / show_desktop / screenshot）、`tag`（写 `last_actions` 的短串）与槽位；模板与内置应用表在
    `fast_cmd.py`，自定义应用放 `fast_commands.toml`（`[apps."名称"] exe=… close=… aliases=[…]`，中文名加引号），
    配置文件损坏静默回退内置表；hassil 未安装时 `match` 恒 None（等价未启用）；
  - 内置应用（开）：记事本 notepad.exe、计算器 calc.exe、画图/画板 mspaint.exe、资源管理器/文件管理器
     explorer.exe、命令提示符/命令行/终端 cmd.exe、任务管理器 taskmgr.exe；**关闭**槽位只含可关闭的
     应用（资源管理器不可关闭，杜绝把桌面杀了）；
  - `run(fm, bridge=None, backend=None, out_dir=None) -> (rc, tag, detail)`：白名单本地动作，
    失败抛 `FastActionError`（由桥回退 planner）；`SystemBackend` 封装 Windows 调用：
    - 开应用：`subprocess.Popen([exe], DETACHED_PROCESS, 不继承管道)`；
    - 关应用：`taskkill /IM <proc> /F`（返回 128=本来没运行视为成功）；
    - 音量：`pycaw`（Windows Core Audio）读取当前标量，上下步进 ±10%，`调到 N` 设 N%（0~100 夹紧），
      静音/取消静音 `SetMute`；
    - 锁屏：`user32.LockWorkStation()`；显示桌面：模拟 `Win+D`（按下/抬起都保证执行）；
    - 截图：`PIL.ImageGrab.grab()` 存 PNG 到桌面（`~/Desktop`，无则 `~/Pictures`，再否则 home；
      `FREEFALL_FAST_SCREENSHOT_DIR` 可覆盖），文件名 `screenshot-YYYYmmdd-HHMMSS(-N).png` 防覆盖，
      返回完整路径；
  - `describe()`：横幅用一句话说明；CLI 自检 `python fast_cmd.py "打开记事本"` 只匹配不执行。
- `voice_bridge.py` 接线：
  - 配置 `--fast-cmd on|off`（默认 on）+ `bridge.toml fast_cmd`；`apply_settings` 解析写回 + 摘要，
    `[配置]` 行加 `fast_cmd=`；横幅新增 `[快路径]` 行；
  - `_run_task` 的 `hand` 段前（声纹/记住/记忆召回/环境注入之后、`busy=True` 之后）尝试快路径：
    - 仅当 `--fast-cmd on`、非 `--dry-run`、非 `--fake-busy` 时调用 `fast_cmd.match(cleaned)`；
      匹配异常/未命中 → 原样执行器；
    - 命中且动作成功：`last_actions=[tag]`、trace `hand.note = "快路径·<tag> (<ms>ms)"`、打印
      `[快路径] 命中 … → …`；后续播报/落档/工作记忆/邮箱接力/刹车语义不变；
    - 命中但动作失败（含异常）：打印 `[快路径] 动作失败(…) → 回退执行器`，照旧走 `self.execute(task_text)`
      （planner），`hand.note = "快路径失败→回退 · 退出码 N"`，不让快路径成为新故障点；
  - 快路径不取代任何上游闸门（唤醒/声纹/指令邮箱/抢话/热停/停止词/记忆/落档全保留），也不改
    `executors.py` 契约。
- `bridge.toml`：新增 `fast_cmd = "on"` 与注释；示例 `fast_commands.toml` 说明写在 README。

## 验证口径
- 单测 `test_fast_cmd.py`：识别（开/关内置与别名、自定义 toml 应用、音量上/下/设/静音/取消、锁屏/显示
  桌面/截图、请求前缀/语气词/标点、中文数字）；护栏（过长/然后/输入/指代/搜/下载/单「打开」等必须不接）；
  动作（假后端：Popen 参数、taskkill 参数与 128、音量夹紧与步进、静音、锁屏、Win+D、截图落盘文件名
  防覆盖、失败抛 FastActionError）；桥接线（apply_settings 默认 on/toml off/CLI 覆盖/非法回退；
  `--fast-cmd` 参数存在；`bridge.toml` 有键；横幅两态；`Bridge` 级端到端：命中走本地不调执行器、
  trace 记快路径、播报正常；失败回退执行器；dry_run/fake_busy/off 跳过；动作异常回退）；
- 真实座舱冒烟（不破坏桌面）：`--text "电脑，打开记事本"` 命中快路径（launch）、`--text "电脑，截图"`
  生成 png、`--text "电脑，音量调到 10"` → 恢复原音量与原静音状态；锁屏/显示桌面只做假后端单测
  （避免打断会话）；
- 回归：`test_text_mode` / `test_harness` / `test_command_mailbox` / `test_executor` 等既有单测全过，
  `eval_harness.py` 4/4；`openspec validate add-fast-command-path --strict`、归档后 `--all --strict`；
- 已知边界（写进文档）：只接单动作短句；带「然后/输入/搜索/它/那个」等回退 planner；`--dry-run` 不真动；
  资源管理器不可关闭；关闭未运行应用视为成功；音量依赖 pycaw，不可用时回退 planner。

## Impact
- 新增：`fast_cmd.py`、`test_fast_cmd.py`、`fast_commands.toml`（示例/可选）、`openspec/specs/fast-command`；
- 修改：`voice_bridge.py`（配置/横幅/hand 段分流/版本号）、`bridge.toml`、`README.md`、`怎么玩.md`、
  `CHANGELOG.md`、`STATUS.md`；
- 依赖：新增 `hassil`（3.13.1，Apache-2.0，纯 Python）→ 带入 PyYAML、unicode-rbnf；`pycaw`（音量，
  带 comtypes/psutil）；都只装在项目 venv312，不装系统级；缺库时优雅回退（match=None / 音量失败回退）；
- 数据：无新增落盘；截图是用户要求的产物（桌面 png）；不读写记忆库。

## 不在本期
- 亮度/媒体播放控制/浏览器打开网页等更多动作（后续按需扩模板与后端方法）；
- 开放语义理解、多步指令、模糊指代（「它」「再大一点」）——仍归 planner + 会话工作记忆；
- 命令行以外的快捷方式/UWP 应用协议启动（`ms-settings:` 等）；
- ②声纹重注册、④主人画像 L1 常驻（本提案完成后按用户排序继续）。
