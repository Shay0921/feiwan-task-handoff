#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""feiwan-task-handoff 技能自测：改规则后跑一遍，确认没把已修好的坑重新踩开。

每个用例都是「一个曾经真实出过的问题」，不是凑数的断言。
用法: python selftest.py [--keep]   （--keep 保留临时目录便于排查）
退出码: 0 全过 / 1 有失败
"""

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lint_handoff as L          # noqa: E402
import scan_handoffs as S         # noqa: E402
from handoff_lib import (parse_frontmatter, is_handoff_file, is_template_name,
                         iter_handoff_docs, normalize_value, HAS_YAML)  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ← {detail}" if detail and not cond else ""))


# ────────────────────────── 样本构造 ──────────────────────────

def fm(key="t1", aliases=("测试",), modules=("m/a",), handoff="true", summary="测试样本"):
    a = ",".join(f'"{x}"' for x in aliases)
    m = ",".join(f'"{x}"' for x in modules)
    return (f"---\nhandoff: {handoff}\ntask_key: {key}\ntask_aliases: [{a}]\n"
            f'task_summary: "{summary}"\nmodules: [{m}]\ncommits: []\n'
            f"version: 1\ncreated: 2026-12-13\nupdated: 2026-12-13\n---\n\n# 交接文档 · 测试\n")


L3_OK = """
## L3 · 状态账本

| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |
|---|---|---|---|---|---|---|---|
| C-001 | 议题甲 | 一句话结论 | ● | 推论 | hy | `a.js:1` | — |
"""


def r_blocks(n):
    out = ["\n## L4 · 迭代流水\n"]
    for r in range(n, 0, -1):
        out.append(f"**R-{r:03d} · 2026-12-13 21:00 · 分析 · 参与者：`hy`**")
        out.append("- 摘要：测试\n")
    return "\n".join(out)


def write(root, name, body):
    p = root / name
    p.write_text(body, encoding="utf-8")
    return p


def issues(path):
    return L.lint_doc(path)["issues"]


def rules(path):
    return [i["rule"] for i in issues(path)]


# ────────────────────────── 用例 ──────────────────────────

def run(root):
    print("\n[1] 结构 ERROR")
    p = write(root, "ok.md", fm() + "\n## L0 · 接手须知\n\n- 现状\n" + L3_OK)
    check("合规文档零问题", issues(p) == [], str(issues(p)))

    p = write(root, "no-l3.md", fm("no-l3") + "\n## L0 · 接手须知\n\n- 现状\n")
    check("缺 L3 报 ERROR", "缺 L3" in rules(p))

    p = write(root, "dup-topic.md", fm("dup") + "\n## L3 · 状态账本\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              "| C-001 | 甲 | 方案一 | ● | 推论 | hy | `a:1` | — |\n"
              "| C-002 | 甲 | 方案二 | ● | 推论 | hy | `a:2` | — |\n")
    check("同议题两条有效报 ERROR", "同议题多有效" in rules(p))

    p = write(root, "no-ev.md", fm("noev") + "\n## L3 · 状态账本\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              "| C-001 | 甲 | 结论 | ✓ | 事实 | hy | — | — |\n")
    check("标 ✓ 但无证据报 ERROR", "无证据标✓" in rules(p))

    p = write(root, "dangling.md", fm("dang") + "\n## L0 · 接手须知\n\n- 见 C-999\n" + L3_OK)
    check("引用不存在的 C-999 报 ERROR", "悬空引用" in rules(p))

    print("\n[2] 假阴性回归（这些曾经静默漏报）")
    p = write(root, "pipe.md", fm("pipe") + "\n## L3 · 状态账本\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              "| C-001 | 参数 | 粉水比 1:15 \\| 1:16 对比 | ● | 推论 | hy | — | — |\n")
    check("结论含转义竖线仍能正确读列", "无证据标✓" in rules(p), "列错位会导致该条漏报")

    check("文件名含「模板」但非模板名 → 仍被识别",
          not is_template_name("handoff-交接文档-模板页改造.md"))
    check("技能自带模板 → 被排除", is_template_name("handoff-template.md"))

    p = write(root, "no-l3-long.md", fm("nol3long") + "\n## L0 · 接手须知\n"
              + "\n".join(f"- 行 {i}" for i in range(380)))
    check("无 L3 的长文档仍报体量", {"缺 L3", "W1 体量超标"} <= set(rules(p)),
          str(rules(p)))

    # frontmatter 行尾注释：装 PyYAML 时 yaml.safe_load 天然处理，没装时兜底解析
    # 会把注释算进值里。后果不是「值脏一点」，是 handoff 变 "true  # 备注" → 判 False
    # → 整份文档被 scan/lint 静默忽略；modules 退化成字符串 → 模块匹配全失配。
    # 两条路径行为必须一致，否则同一份文档在不同机器上判定不同。
    inline = write(root, "inline-comment.md",
                   '---\nhandoff: true  # 这是交接文档\ntask_key: inline-key  # 稳定不变\n'
                   'task_aliases: ["注释", "行尾"]  # 别名\n'
                   'task_summary: "修了 #123 号问题"  # 真注释\n'
                   'modules: ["m/c"]  # 主战场\n---\n\n## L3 · 状态账本\n')
    ifm = parse_frontmatter(inline.read_text(encoding="utf-8"))
    check("handoff 带行尾注释仍被识别为交接文档",
          is_handoff_file(inline, ifm), str(ifm.get("handoff")))
    check("task_key/modules 行尾注释不污染值",
          ifm.get("task_key") == "inline-key" and ifm.get("modules") == ["m/c"], str(ifm))
    check("引号内的 # 不被当注释剥掉",
          ifm.get("task_summary") == "修了 #123 号问题", repr(ifm.get("task_summary")))

    # 行内数组的元素里带 ` # `：正则版会把它截断成 '["a'（数组退化成字符串，
    # 别名匹配全失配且不报错）。必须逐字符扫描、只认引号外的 #。
    hash_arr = parse_frontmatter('---\nhandoff: true\ntask_aliases: ["a # b", "c"]  # 尾注\n---\n')
    check("行内数组元素含 # 不被截断、数组后的尾注仍被剥",
          hash_arr.get("task_aliases") == ["a # b", "c"], repr(hash_arr.get("task_aliases")))

    # 装了 PyYAML 时 handoff 解析成 bool True，没装时是字符串 'true'。
    # 两条路径的识别结果必须一致——is_handoff_file 靠 str().lower() 兼容两者。
    check("handoff 为 bool True（PyYAML 路径）也被识别为交接文档",
          is_handoff_file(inline, {"handoff": True}), "bool True")

    # PyYAML 会做类型推断：created → datetime.date、version → int、handoff → bool。
    # 不归一的话 scan --format json 在 json.dumps 抛 TypeError（实测退出码 1），
    # 装过 PyYAML 的机器上去重步骤直接不可用。兜底解析天然全是字符串。
    import datetime as _dt
    check("PyYAML 推断出的 date/int/bool 被归一为字符串",
          normalize_value(_dt.date(2026, 12, 13)) == "2026-12-13"
          and normalize_value(3) == "3"
          and normalize_value(True) == "true"
          and normalize_value(["a", 1]) == ["a", "1"]
          and normalize_value(None) == "",
          f"date={normalize_value(_dt.date(2026,12,13))!r} int={normalize_value(3)!r} bool={normalize_value(True)!r}")
    if HAS_YAML:
        # 装了 PyYAML 才有意义：同一段 frontmatter 两条路径必须给出完全相同的 dict
        _same = parse_frontmatter('---\nhandoff: true\ncreated: 2026-12-13\nversion: 3\n---\n')
        check("[PyYAML] 真实 PyYAML 解析结果与兜底路径同型同值",
              _same == {"handoff": "true", "created": "2026-12-13", "version": "3"}, repr(_same))

    # 上面那条只测了 normalize_value 函数本身——函数对、但 parse_frontmatter 忘了调用它，
    # 真机上照样崩。用假 yaml 模块注入，让「没装 PyYAML 的机器」也能验证这段接线。
    import types as _types
    import handoff_lib as _H
    _fake = _types.ModuleType("yaml")
    _fake.safe_load = lambda _s: {"handoff": True, "created": _dt.date(2026, 12, 13), "version": 3}
    _orig_yaml, _orig_flag = getattr(_H, "yaml", None), _H.HAS_YAML
    _H.yaml, _H.HAS_YAML = _fake, True
    try:
        _wired = parse_frontmatter("---\nplaceholder: 1\n---\n")
    finally:
        _H.HAS_YAML = _orig_flag
        if _orig_yaml is None:
            del _H.yaml
        else:
            _H.yaml = _orig_yaml
    check("PyYAML 分支确实调用了归一化（假 yaml 注入，任何环境可测）",
          _wired == {"handoff": "true", "created": "2026-12-13", "version": "3"}, repr(_wired))

    # BOM：记事本存「UTF-8」默认带 BOM，BOM 让 text.startswith("---") 判 False
    # → 整份文档被静默忽略（实测 0 份），scan 会建议新建而不是更新 → 重复建档。
    write(root, "handoff-bom.md", "\ufeff---\nhandoff: true\ntask_key: bom-key\n---\n\n## L3 · 状态账本\n")
    check("带 BOM 的文档仍被收集（记事本默认保存格式）",
          any(p.name == "handoff-bom.md" for p, _, _ in iter_handoff_docs(root)), "未收集到")

    # 块标量 | 与 >：不支持会解析成字面量 '|'，task_summary 匹配不到旧文档 → 去重失效。
    _blk = parse_frontmatter('---\nhandoff: true\ntask_summary: |\n  第一行\n  第二行\n---\n')
    check("块标量 | 被解析为多行文本",
          _blk.get("task_summary") == "第一行\n第二行", repr(_blk.get("task_summary")))
    _blk2 = parse_frontmatter('---\nhandoff: true\ntask_summary: >\n  第一行\n  第二行\n---\n')
    check("块标量 > 被解析为折叠文本",
          _blk2.get("task_summary") == "第一行 第二行", repr(_blk2.get("task_summary")))

    print("\n[3] 体量 WARN")
    p = write(root, "big.md", fm("big") + "\n## L0 · 接手须知\n\n- 现状\n"
              + L3_OK + "\n## L5 · 附录\n" + "\n".join(f"- 行 {i}" for i in range(320)))
    check("W1 全文超 300 行", "W1 体量超标" in rules(p))

    p = write(root, "l0.md", fm("l0") + "\n## L0 · 接手须知\n"
              + "\n".join(f"- 现状 {i}" for i in range(70))
              + "\n\n## L3 · 状态账本\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              "| C-001 | 甲 | 结论 | ● | 推论 | hy | `a:1` | — |\n")
    check("W2 L0 超 60 行（L1 缺失时不吞全文）", "W2 L0超一屏" in rules(p), str(rules(p)))

    long_concl = "这一条结论被写成了整整一段话，" * 15   # 16 字 × 15 = 240 > 200
    p = write(root, "w3.md", fm("w3") + "\n## L3 · 状态账本\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              f"| C-001 | 甲 | {long_concl} | ● | 推论 | hy | `a:1` | — |\n")
    check("W3 单条结论超 200 字", "W3 结论过长" in rules(p))

    tpl_note = "\n> 超过 30 条时蒸馏：旧流水外链到 `归档/<task_key>-Rxxx-Ryyy.md`。\n"
    p = write(root, "w4-false.md", fm("w4f") + "\n## L0 · 接手须知\n\n- 现状\n"
              + L3_OK + r_blocks(35) + tpl_note)
    check("W4 模板提示句不算归档锚点（曾假阴性）", "W4 未蒸馏" in rules(p), str(rules(p)))

    p = write(root, "w4-true.md", fm("w4t") + "\n## L0 · 接手须知\n\n- 现状\n"
              + L3_OK + r_blocks(35) + "\n> R-001~R-020 已归档 → `归档/w4t-R001-R020.md`\n")
    check("W4 真锚点存在则不报", "W4 未蒸馏" not in rules(p))

    # 流水条数只认行首编号：区间说明里的 R-001~R-035 不是 35 条流水
    p = write(root, "w4-range.md", fm("w4r") + "\n## L0 · 接手须知\n\n- 现状\n"
              + L3_OK + r_blocks(28) + "\n> 早期 R-001~R-035 的讨论见另一份文档\n")
    check("区间说明不虚增流水条数（曾误报 W4）", "W4 未蒸馏" not in rules(p), str(rules(p)))

    # 链接 URL 不该计入结论字数，否则结论里放一个长链接就误报
    link = "见 [设计稿](https://example.com/" + "a" * 120 + ")"
    p = write(root, "w3-link.md", fm("w3link") + "\n## L3 · 状态账本\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              f"| C-001 | 甲 | 结论{link} | ● | 推论 | hy | `a:1` | — |\n")
    check("W3 不计 markdown 链接的 URL", "W3 结论过长" not in rules(p), str(rules(p)))

    # 已废弃子表列布局不同（6 列），不能套用当前有效表的列下标
    p = write(root, "l3-deprecated.md", fm("l3dep") + "\n## L3 · 状态账本\n\n"
              "### 当前有效 / 已采纳 / 已验证\n\n"
              "| ID | 议题 | 结论 | 状态 | 来源 | 提出者 | 证据 | 最后确认 |\n"
              "|---|---|---|---|---|---|---|---|\n"
              "| C-001 | 甲 | 短结论 | ● | 推论 | hy | `a:1` | — |\n\n"
              "### 已废弃 / 被替换（保留正文，警示后人）\n\n"
              "| ID | 议题 | 曾经的结论 | 状态 | 废弃原因 / 取代者 | 废弃时间 |\n"
              "|---|---|---|---|---|---|\n"
              f"| C-002 | 乙 | {long_concl} | ✗ | 被证伪 | 12-13 |\n")
    check("已废弃子表的长结论不报 W3", "W3 结论过长" not in rules(p), str(rules(p)))
    check("已废弃子表不参与有效态判定（证据列不存在）",
          not [i for i in issues(p) if i["level"] == "ERROR"], str(issues(p)))

    print("\n[4] 草稿隔离")
    draft = write(root, "draft-某功能.md",
                  '---\ndraft: true\nhandoff: false\ntask_summary: "草稿"\n---\n\n# 草稿\n\n- 方案\n')
    check("草稿不被识别为交接文档",
          not is_handoff_file(draft, parse_frontmatter(draft.read_text(encoding="utf-8"))))
    docs = S.scan(root)
    check("草稿不进 scan 结果", all("draft-" not in d["path"] for d in docs))
    cur = {"task_key": "t1", "aliases": [], "modules": [], "commits": [], "summary": ""}
    key_counts = [d for d in docs if d["task_key"] == "t1"]
    check("草稿与 handoff 同 key 不触发重复告警", len(key_counts) == 1)

    print("\n[5] 去重判定")
    write(root, "handoff-A.md", fm("share-copy", ("分享文案", "生成文案"), ("miniprogram/skills",)))
    write(root, "handoff-B.md", fm("share-copy-v2", ("分享文案", "生成文案"), ("miniprogram/skills",)))
    cur = {"task_key": "share-copy", "aliases": ["分享文案", "生成文案"],
           "modules": ["miniprogram/skills"], "commits": [], "summary": ""}
    hits = []
    for d in S.scan(root):
        m = S.match(cur, d)
        if m["type"] in ("hard", "strong"):
            hits.append({"path": d["path"], "match_type": m["type"], "score": m["score"]})
    check("硬命中唯一", len([h for h in hits if h["match_type"] == "hard"]) == 1)
    check("同时存在强命中文档（供 multi_match_warning 使用）", len(hits) > 1)

    targets, multi = S.resolve_targets(hits)
    check("硬命中存在时 targets 只给那一份", len(targets) == 1
          and "handoff-A.md" in targets[0], str(targets))
    check("多命中给出合并告警", len(multi) == 1 and len(multi[0]["others"]) >= 1)

    only_strong = [h for h in hits if h["match_type"] != "hard"]
    # 再造一份强命中，凑成「两份强命中且无硬命中」这个分支（单份强命中不该告警）
    write(root, "handoff-C.md", fm("share-copy-v3", ("分享文案", "生成文案"), ("miniprogram/skills",)))
    for d in S.scan(root):
        m = S.match(cur, d)
        if m["type"] == "strong" and "handoff-C.md" in d["path"]:
            only_strong.append({"path": d["path"], "match_type": "strong", "score": m["score"]})
    targets2, multi2 = S.resolve_targets(only_strong)
    check("多份强命中时全部列为 targets 并提示确认",
          len(targets2) == len(only_strong) == 2 and len(multi2) == 1, f"{len(targets2)}/{len(only_strong)}/{len(multi2)}")

    # 同一 task_key 两份 handoff → 必须报重复（这是禁令的机器校验，不能被本次改动碰坏）
    write(root, "handoff-dup1.md", fm("dup-key", ("重复",), ("m/d",)))
    write(root, "handoff-dup2.md", fm("dup-key", ("重复",), ("m/d",)))
    keys = [d["task_key"] for d in S.scan(root)]
    check("同 task_key 两份都被扫到（供 duplicate_key_warning 计数）",
          keys.count("dup-key") == 2, str(keys))

    print("\n[6] 收集口径单一（iter_handoff_docs 是唯一入口）")
    # scan 与 lint 曾经各自写一遍「rglob → 排除目录 → 读盘 → 解析 → 判 handoff」，
    # 两处一旦不同步，同一个工作区会被两个脚本看出不同的文档集合。
    collected = list(iter_handoff_docs(root))
    check("iter_handoff_docs 与 scan 看到的文档集合完全一致",
          [str(p) for p, _, _ in collected] == [d["path"] for d in S.scan(root)],
          f"{len(collected)} vs {len(S.scan(root))}")

    # 排除目录必须生效：把一份合法 handoff 塞进 node_modules，两个脚本都不该看见它
    nm = root / "node_modules" / "pkg"
    nm.mkdir(parents=True)
    (nm / "handoff-hidden.md").write_text(fm("hidden-key", ("隐藏",), ("m/h",)), encoding="utf-8")
    check("排除目录内的 handoff 不被收集",
          all("node_modules" not in str(p) for p, _, _ in iter_handoff_docs(root)))
    check("排除目录内的 handoff 不进 scan 结果",
          all("node_modules" not in d["path"] for d in S.scan(root)))

    # lint_doc 接受预读 text/fm 时必须真的用传入内容，而不是偷偷重读盘——省掉那次读盘正是重构的目的。
    # 只在磁盘上放合规文档、传入「删掉 L3 段」的内容：只有用了传入 text 才会报「缺 L3」。
    sample = write(root, "handoff-eq.md", fm("eq-key", ("等价",), ("m/e",)) + L3_OK)
    text = sample.read_text(encoding="utf-8")
    check("lint_doc 同内容时传参版与自读版结果一致",
          L.lint_doc(sample) == L.lint_doc(sample, text, parse_frontmatter(text)))
    stale = text.replace(L3_OK, "")
    stale_rules = [i["rule"] for i in L.lint_doc(sample, stale, parse_frontmatter(stale))["issues"]]
    check("lint_doc 传参版按传入内容判定（未偷偷重读盘）",
          "缺 L3" in stale_rules, str(stale_rules))


def main():
    ap = argparse.ArgumentParser(description="feiwan-task-handoff 自测")
    ap.add_argument("--keep", action="store_true", help="保留临时目录")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="handoff-selftest-"))
    try:
        run(tmp)
    finally:
        if args.keep:
            print(f"\n临时目录保留: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    total = len(PASS) + len(FAIL)
    print(f"\n{'='*46}\n{len(PASS)}/{total} 通过" + (f"，{len(FAIL)} 失败" if FAIL else ""))
    if FAIL:
        for f in FAIL:
            print(f"  FAIL: {f}")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
