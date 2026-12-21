#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交接文档轻量校验器：只报告不修改文件。

ERROR（五项硬约束，有则退出码非 0）：
  1. 必填 frontmatter（task_key / task_aliases / task_summary）
  2. L3 存在
  3. L3 同议题多有效
  4. L3 无证据标有效态
  5. L2/L4/L5 引用的 C-xxx 必须在 L3 存在（悬空引用）

WARN（四项体量，不阻塞退出码，但应在当次会话内按 references/rules.md §8 归并重写表处理）：
  W1 全文 > 300 行
  W2 L0 接手须知 > 60 行
  W3 单条 L3 结论 > 200 字（剥离 markdown 标记后计；只查「当前有效」子表）
  W4 L4 流水 > 30 条且找不到真实归档锚点

用法: python lint_handoff.py --root <workspace> [--format json|text]
"""

import argparse
import json
import re
import sys
from pathlib import Path

from handoff_lib import parse_frontmatter as parse_fm, iter_handoff_docs

# 体量阈值：与 references/rules.md §2 容量红线保持一致
MAX_TOTAL_LINES = 300
MAX_L0_LINES = 60
MAX_CONCLUSION_CHARS = 200
MAX_R_FLOW = 30

# 表格行切分：只按未转义的竖线切，否则结论里的 `1:15 \| 1:16` 会让整行错列，
# 状态列读到垃圾值 → 该报的 ERROR 静默漏掉（假阴性比误报更危险）。
ROW_SPLIT = re.compile(r"(?<!\\)\|")

# 真实归档锚点：必须同时出现归档路径与流水编号区间，或明确的「已归档」字样。
# 不能用「出现『归档』二字」判定——模板自带的填写提示里就有「归档/<task_key>-Rxxx-Ryyy.md」，
# 照抄模板的文档会被误判为已归档，W4 永不触发。
ARCHIVE_PATH = re.compile(r"归档/\S*\.md|archived?:")
ARCHIVE_DONE = re.compile(r"已归档|已迁移至归档|archived\s*→")
R_RANGE = re.compile(r"R-\d+")
# 流水条目只认行首编号（`**R-006 · ...` 或 `R-006 · ...`）。
# 不能用 R_RANGE 全量统计——归档锚点里的 `R-001~R-020` 会被算成 20 条流水，
# 25 条真实流水 + 一条区间说明就可能越过 30 条红线误报 W4。
R_FLOW_HEAD = re.compile(r"^\*{0,2}R-\d+", re.M)


def split_row(line):
    """把 markdown 表格行切成单元格，正确处理 `\\|` 转义。"""
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [c.strip().replace("\\|", "|") for c in ROW_SPLIT.split(body)]


def section_bounds(lines):
    """各层标题的 0-based 行号。"""
    heads = {}
    for i, line in enumerate(lines):
        m = re.match(r"^##\s+(L[0-5])\b", line)
        if m:
            heads[m.group(1)] = i
    return heads


def section_end(heads, layer, total):
    """某层的结束行（0-based，不含）：下一个存在的层标题，没有则到文末。

    不能只找「下一层」——L1 缺失时用 len(lines) 兜底会把全文都算进 L0，
    一屏红线永远误报。
    """
    start = heads[layer]
    return min((i for i in heads.values() if i > start), default=total)


def volume_warns(lines, secs):
    """四项体量告警。与 ERROR 解耦：结构坏掉的文档同样要报体积。"""
    out = []
    total = len(lines)

    if total > MAX_TOTAL_LINES:
        out.append({"level": "WARN", "rule": "W1 体量超标",
                    "msg": f"全文 {total} 行（上限 {MAX_TOTAL_LINES}），"
                           f"按 rules §8 归并重写表做一次归并", "line": 0})

    if "L0" in secs:
        l0_len = section_end(secs, "L0", total) - secs["L0"]
        if l0_len > MAX_L0_LINES:
            out.append({"level": "WARN", "rule": "W2 L0超一屏",
                        "msg": f"L0 接手须知 {l0_len} 行（上限 {MAX_L0_LINES}），"
                               f"细节移到 L5 或配套文档", "line": secs["L0"] + 1})

    if "L4" in secs:
        l4_slice = lines[secs["L4"]:section_end(secs, "L4", total)]
        r_count = len(R_FLOW_HEAD.findall("\n".join(l4_slice)))
        # 锚点判定见 ARCHIVE_PATH 注释：必须是真锚点，不能是模板提示句
        has_archive = any(
            ARCHIVE_DONE.search(l) or (ARCHIVE_PATH.search(l) and R_RANGE.search(l))
            for l in l4_slice
        )
        if r_count > MAX_R_FLOW and not has_archive:
            out.append({"level": "WARN", "rule": "W4 未蒸馏",
                        "msg": f"L4 有 {r_count} 条流水（上限 {MAX_R_FLOW}）且找不到真实归档锚点，"
                               f"按 rules §8 蒸馏到 归档/ 并在 L4 留锚点（含 R 编号区间）",
                        "line": secs["L4"] + 1})

    return out


def readable_len(text):
    """剥离 markdown 标记后的可读字数：`**`/反引号/`<br>` 不算正文，链接只算文字。"""
    t = re.sub(r"</?br\s*/?>", "", text, flags=re.I)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)   # [文字](超长URL) → 只留文字
    t = t.replace("**", "").replace("`", "")
    return len(t.strip())


def lint_doc(path, text=None, fm=None):
    """校验单份文档。text/fm 可由 iter_handoff_docs 传入，省掉二次读盘与二次解析；
    不传时自行读取，保证 selftest 等单点调用仍可用。"""
    if text is None:
        text = path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    if fm is None:
        fm = parse_fm(text)
    secs = section_bounds(lines)
    issues = []

    def add(rule, msg, line_no=0):
        issues.append({"level": "ERROR", "rule": rule, "msg": msg, "line": line_no})

    # 1. 必填 frontmatter
    for field in ("task_key", "task_aliases", "task_summary"):
        if not fm.get(field):
            add("必填字段", f"frontmatter 缺 {field}", 1)

    # 2. 缺 L3 → 结构不可用。但体量告警照报，否则一份 1000 行无 L3 的文档只得到一条提示。
    if "L3" not in secs:
        add("缺 L3", "文档没有 L3 状态账本段，无法作为交接文档使用", 0)
        issues.extend(volume_warns(lines, secs))
        return {"path": str(path), "issues": issues}

    l3_start = secs["L3"]
    l3_end = section_end(secs, "L3", len(lines))
    l3_slice = lines[l3_start:l3_end]

    # L3 内可能有两张列布局不同的表：当前有效 8 列、已废弃 6 列（ID/议题/曾经的结论/状态/废弃原因/废弃时间）。
    # 共用一套列下标会让「证据」列读到「废弃时间」，W3 也会把「曾经的结论」算进 200 字红线。
    # 所以按 `###` 子标题切换上下文：子表各自定列，废弃子表只收 ID、不做有效态与字数判定。
    # 默认下标针对 **7 列旧格式**：| ID | 议题 | 结论 | 状态 | 来源 | 证据 | 最后确认 |
    # （无「提出者」列，证据落在第 6 个位置 = 索引 5）。
    # 8 列标准格式的证据在索引 6，由 header_idx() 按列名动态定位，走不到本默认值；
    # 所以这里的 5 不是笔误，是旧格式兜底——**改成 6 会让 7 列旧文档静默漏报**（读到「最后确认」列）。
    DEFAULT_IDX = {"topic": 1, "conclusion": 2, "status": 3, "evidence": 5}
    DEPRECATED_HINT = re.compile(r"废弃|被替换|deprecated", re.I)
    TABLE_HEAD = re.compile(r"ID.*议题.*结论.*状态")
    SUB_HEAD = re.compile(r"^#{3,4}\s")

    def header_idx(line):
        """按表头列名定位下标；旧文档缺列时退回默认位置。"""
        header = split_row(line)

        def col(name, default, _h=header):
            return next((i for i, h in enumerate(_h) if name in h), default)

        return {"topic": col("议题", 1), "conclusion": col("结论", 2),
                "status": col("状态", 3), "evidence": col("证据", 5)}

    idx = DEFAULT_IDX
    in_deprecated = False
    l3_ids = set()
    topic_status = {}
    for i, l in enumerate(l3_slice, start=l3_start + 1):
        stripped = l.strip()
        if SUB_HEAD.match(stripped):
            in_deprecated = bool(DEPRECATED_HINT.search(stripped))
            idx = DEFAULT_IDX
            continue
        if not stripped.startswith("|"):
            continue
        l3_ids.update(re.findall(r"\bC-\d+\b", l))
        cells = split_row(l)
        if not (cells and re.match(r"^C-\d+", cells[0])):
            if TABLE_HEAD.search(l):
                idx = header_idx(l)
            continue
        if in_deprecated:
            continue      # 废弃子表是留档正文，不判有效态、不判字数
        cid = cells[0]
        topic = cells[idx["topic"]] if len(cells) > idx["topic"] else ""
        status = cells[idx["status"]] if len(cells) > idx["status"] else ""
        evidence = cells[idx["evidence"]] if len(cells) > idx["evidence"] else ""
        conclusion = cells[idx["conclusion"]] if len(cells) > idx["conclusion"] else ""

        # W3 单条结论过长：结论该是一句话，展开说明属于 L5 或配套文档
        n = readable_len(conclusion)
        if n > MAX_CONCLUSION_CHARS:
            issues.append({"level": "WARN", "rule": "W3 结论过长",
                           "msg": f"{cid} 结论 {n} 字（上限 {MAX_CONCLUSION_CHARS}），"
                                  f"压成一句话，展开说明移到 L5 或配套文档", "line": i})

        if status[:1] in ("✓", "◆", "●"):
            # 4. 无证据标有效态
            if not evidence or evidence in ("—", "-"):
                add("无证据标✓", f"{cid} 状态 {status[:1]} 但证据为空", i)
            # 3. 同议题多有效
            topic_status.setdefault(topic, []).append((cid, i))

    for topic, entries in topic_status.items():
        if len(entries) > 1:
            add("同议题多有效",
                f"议题「{topic}」有 {len(entries)} 条有效态: {', '.join(e[0] for e in entries)}",
                entries[0][1])

    # 5. 悬空引用：除 L3 段本身外，其余任何位置引用的 C-xxx 都必须已在 L3 定义
    for i, l in enumerate(lines, start=1):
        if l3_start + 1 <= i <= l3_end:
            continue
        for ref in re.findall(r"\bC-\d+\b", l):
            if ref not in l3_ids:
                add("悬空引用", f"引用了不存在的 {ref}", i)

    issues.extend(volume_warns(lines, secs))
    return {"path": str(path), "issues": issues}


def main():
    ap = argparse.ArgumentParser(description="交接文档轻量校验器（五项硬约束 ERROR + 四项体量 WARN）")
    ap.add_argument("--root", required=True, help="工作区绝对路径")
    ap.add_argument("--format", choices=["json", "text"], default="text")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"工作区目录不存在: {root}", file=sys.stderr)
        sys.exit(2)

    docs = [lint_doc(path, text, fm) for path, text, fm in iter_handoff_docs(root)]

    errors = sum(1 for d in docs for i in d["issues"] if i["level"] == "ERROR")
    warns = sum(1 for d in docs for i in d["issues"] if i["level"] == "WARN")

    if args.format == "json":
        print(json.dumps({"docs": docs, "errors": errors, "warns": warns},
                         ensure_ascii=False, indent=2))
    else:
        print(f"校验 {len(docs)} 份交接文档：{errors} ERROR, {warns} WARN")
        for d in docs:
            if not d["issues"]:
                continue
            print(f"\n{d['path']}")
            for i in d["issues"]:
                loc = f"L{i['line']}" if i["line"] else "-"
                print(f"  [{i['level']}] {loc} {i['rule']}: {i['msg']}")

    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
