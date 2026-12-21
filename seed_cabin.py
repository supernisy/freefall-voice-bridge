"""座舱库种子复制（cabin-seed）：把个人库存量记忆复制一份进座舱库作为 L4 背景底库。

已由 mem_carry.py 的 `personal-to-cabin` 覆盖（功能超集：补新 + --update 刷新副本 +
--since/--type/--keyword 筛选 + 冲突保护 + 备份/rebuild + --json，默认 dry-run）；
本脚本保留兼容、仍可用，新用法见 `python mem_carry.py --help`。

背景（2026-12-20 用户拍板）：本机记忆就在本机；座舱库与个人库分开维护、不互通。
迁移方式：**不蒸馏，原样复制**（信息无损；文件即真相源，以后想蒸馏随时可做）。

规则：
  - 个人库 ~/.letme-remember/data/store/*.md → 座舱库 ~/.letme-remember/data-cabin/store/
  - 座舱库已有的同名条目跳过（以座舱库为准，绝不覆盖管家层数据）
  - 副本 author 统一为 `import:` 前缀（原 import:* 不动；user-direct 等改写为
    `import:personal-copy`，provenance 原样保留）——座舱库据此区分：
      author 以 import: 开头 = 背景底库（L4，默认不注入，仅显式记忆意图/full 档召回）
      其余（voice-bridge / user-direct 口述写入）= 管家层（L1~L3）
  - 复制完 `mem.py rebuild --data-dir 座舱库` 重建索引
  - 幂等：重复执行只补缺；--dry-run 只打印计划不落盘

用法：
  python seed_cabin.py --dry-run
  python seed_cabin.py
"""
import argparse
import glob
import os
import re
import subprocess
import sys

MEM_PY = "C:/letme-remember/mem.py"
DEFAULT_FROM = os.path.join(os.path.expanduser("~"), ".letme-remember", "data")
DEFAULT_TO = os.path.join(os.path.expanduser("~"), ".letme-remember", "data-cabin")
COPY_AUTHOR = "import:personal-copy"
AUTHOR_RE = re.compile(r"(?m)^author:([ \t]*)(.*?)(\r?)$")


def entry_author(text):
    """取 frontmatter 里的 author 值（取不到返回空串）。"""
    m = AUTHOR_RE.search(text or "")
    return (m.group(2) or "").strip() if m else ""


def normalize_author(text):
    """author 规整：已是 import: 前缀原样返回；否则改写成 COPY_AUTHOR（保留行尾）。
    返回 (新文本, 是否改写, 原 author)。"""
    old = entry_author(text)
    if old.startswith("import:"):
        return text, False, old
    new = AUTHOR_RE.sub(
        lambda m: "author:%s%s%s" % (m.group(1), COPY_AUTHOR, m.group(3)), text, count=1)
    return new, new != text, old


def seed(src_dir, dst_dir, dry_run=False, rebuild=True):
    src_store = os.path.join(src_dir, "store")
    dst_store = os.path.join(dst_dir, "store")
    st = {"copied": 0, "skipped": 0, "author_fixed": 0, "fixed": [], "rebuild": None}
    if not os.path.isdir(src_store):
        print(f"[seed] 源库不存在: {src_store}")
        return None
    if not os.path.isdir(dst_store):
        if dry_run:
            print(f"[seed] 座舱库未初始化，将执行 mem.py init --no-sample → {dst_dir}")
        else:
            os.makedirs(dst_dir, exist_ok=True)
            subprocess.run([sys.executable, MEM_PY, "init", "--data-dir", dst_dir, "--no-sample"],
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
    for p in sorted(glob.glob(os.path.join(src_store, "*.md"))):
        name = os.path.basename(p)
        target = os.path.join(dst_store, name)
        if os.path.exists(target):
            st["skipped"] += 1
            continue
        raw = open(p, "rb").read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            st["skipped"] += 1
            continue
        new, changed, old = normalize_author(text)
        if changed:
            st["author_fixed"] += 1
            if len(st["fixed"]) < 20:
                st["fixed"].append((name, old, COPY_AUTHOR))
        st["copied"] += 1
        if not dry_run:
            with open(target, "wb") as f:
                f.write(new.encode("utf-8"))
    if dry_run:
        return st
    if rebuild and st["copied"] > 0:
        r = subprocess.run([sys.executable, MEM_PY, "rebuild", "--data-dir", dst_dir],
                           capture_output=True, text=True, encoding="utf-8", timeout=300)
        st["rebuild"] = (r.returncode, (r.stdout or "").strip()[-300:], (r.stderr or "").strip()[-300:])
    return st


def main():
    ap = argparse.ArgumentParser(description="把个人库记忆复制进座舱库作为 L4 背景底库（不蒸馏、幂等）")
    ap.add_argument("--from", dest="src", default=DEFAULT_FROM)
    ap.add_argument("--to", dest="dst", default=DEFAULT_TO)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-rebuild", action="store_true")
    a = ap.parse_args()
    print(f"[seed] 源   = {a.src}")
    print(f"[seed] 目标 = {a.dst}" + ("  (dry-run 不落盘)" if a.dry_run else ""))
    st = seed(a.src, a.dst, dry_run=a.dry_run, rebuild=not a.no_rebuild)
    if st is None:
        sys.exit(1)
    print(f"[seed] 复制 {st['copied']} 条，跳过已存在 {st['skipped']} 条，author 规整 {st['author_fixed']} 条")
    for name, old, new in st["fixed"]:
        print(f"  author 改写: {name}  {old or '(空)'} → {new}")
    if st["rebuild"] is not None:
        rc, out, err = st["rebuild"]
        print(f"[seed] rebuild rc={rc} {out} {err}".strip())
        if rc != 0:
            sys.exit(rc)
    if not a.dry_run:
        n = len(glob.glob(os.path.join(a.dst, "store", "*.md")))
        print(f"[seed] 座舱库现有 {n} 条")


if __name__ == "__main__":
    main()
