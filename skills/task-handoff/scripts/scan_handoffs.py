#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交接文档去重扫描器。

扫描项目工作区内所有交接文档，按任务指纹（task_key / 别名 / 模块 / commit）
判定当前任务是"更新已有"还是"新建"，防止同一任务被重复建档。

用法:
  python scan_handoffs.py --root <工作区绝对路径> \
      --task-key <slug> --aliases "别名1,别名2" --modules "模块1,模块2" [--commits "hash1,hash2"]

输出: JSON 对象，含 matches / suspects / verdict / targets。
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from handoff_lib import (
    iter_handoff_docs, norm, path_norm,
    module_match, alias_match, dedupe_substr, commit_match,
)


def scan(root):
    """扫描工作区，返回所有交接文档的元数据（收集口径见 handoff_lib.iter_handoff_docs）。"""
    results = []
    for path, _text, fm in iter_handoff_docs(root):
        results.append({
            "path": str(path),
            "task_key": fm.get("task_key", ""),
            "aliases": fm.get("task_aliases", fm.get("aliases", [])) or [],
            "summary": fm.get("task_summary", fm.get("summary", "")),
            "modules": fm.get("modules", []) or [],
            "commits": fm.get("commits", []) or [],
            "version": fm.get("version", ""),
            "created": fm.get("created", ""),
            "updated": fm.get("updated", ""),
        })
    return results


def match(current, existing):
    """计算当前任务与一份已有文档的匹配分与命中类型。"""
    cur_key = norm(current["task_key"])
    doc_key = norm(existing["task_key"])
    reasons = []

    # 硬命中：task_key 一致
    if cur_key and doc_key and cur_key == doc_key:
        return {"score": 100, "type": "hard", "reasons": ["task_key 完全一致"]}

    score = 0
    signal_types = set()

    # 别名命中：子串匹配覆盖"归一" vs "字段归一"这类叫法差异。
    # 按 current 侧去重计数（P0-2）：一个 current 别名无论匹配到 existing 多少个变体
    # （如 ["归一","归一化","字段归一"]）都只算一次，避免一个概念被数成两次强命中。
    # 展示时再用 dedupe_substr 去掉 current 侧互为子串的词，保持输出干净。
    alias_hits = [
        a for a in current["aliases"]
        if any(alias_match(a, b) for b in existing["aliases"])
    ]
    alias_count = len(alias_hits)
    if alias_count:
        score += 15 * alias_count
        signal_types.add("alias")
        reasons.append("别名重合: " + ", ".join(sorted(dedupe_substr(alias_hits))))

    # 模块命中：用路径前缀关系而非 token 交集（P0-1）。
    # 父/子目录互相命中（同一任务不同粒度），但同级子目录 enum/display 不命中。
    # 按 current 侧去重计数（P0-2）；再按父子去重（N4）：current 同时列父子只算一个
    # 粒度，保留更具体的子目录——兑现 SKILL.md「父/子目录算一个粒度」的承诺。
    module_hits_raw = {
        a for a in current["modules"]
        if any(module_match(a, b) for b in existing["modules"])
    }
    module_hits = set()
    for m in sorted(module_hits_raw, key=lambda x: len(path_norm(x)), reverse=True):
        pm = path_norm(m)
        if not any(path_norm(k).startswith(pm + "/") for k in module_hits):
            module_hits.add(m)
    if module_hits:
        score += 15 * len(module_hits)
        signal_types.add("module")
        reasons.append("模块重合: " + ", ".join(sorted(module_hits)))

    # commit 命中：前缀匹配，长短写都能认出
    commit_hits = set()
    for a in current["commits"]:
        for b in existing["commits"]:
            if commit_match(a, b):
                commit_hits.add(b)
    if commit_hits:
        score += 35 * len(commit_hits)
        signal_types.add("commit")
        reasons.append("commit 重合: " + ", ".join(sorted(commit_hits)))

    # 摘要弱重合：只对短摘要做包含判断，避免中文长句误命中
    cs, ds = norm(current["summary"]), norm(existing["summary"])
    if cs and ds and len(cs) <= 20 and len(ds) <= 20 and (cs in ds or ds in cs):
        score += 10
        signal_types.add("summary")
        reasons.append("任务摘要互相包含")

    # strong 条件（满足其一）：
    #   1) 至少两类不同信号同时命中（如 commit + 模块）；
    #   2) 单类信号但足够强：2 个及以上去重别名，或 2 个及以上去重模块。
    # 单个 commit / 单个模块命中不足以构成强命中，避免误合并。
    strong_by_mixed = score >= 30 and len(signal_types) >= 2
    strong_by_alias = alias_count >= 2
    strong_by_module = len(module_hits) >= 2
    if strong_by_mixed or strong_by_alias or strong_by_module:
        kind = "strong"
    elif score > 0:
        kind = "weak"
    else:
        kind = "none"
    return {"score": score, "type": kind, "reasons": reasons, "signal_types": sorted(signal_types)}


def split_list(value):
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


def pick_keeper(entries):
    """重复 task_key 的建议保留份：created 最早，缺失视为最晚。仅建议，不自动删。"""
    return min(entries, key=lambda d: str(d.get("created", "9999-99-99")))


def resolve_targets(matches):
    """从命中集合里选出真正该更新的文件。

    硬命中（task_key 一致）是本体，只更新它；同时存在的强命中文档属于「同一任务被建了两份」，
    列进 multi_match_warning 待合并，而不是一起更新——否则同一任务会出现两条流水。
    """
    multi = []
    if not matches:
        return [], multi
    hard = [m for m in matches if m["match_type"] == "hard"]
    if hard:
        targets = [m["path"] for m in hard]
        extra = [m["path"] for m in matches if m["match_type"] != "hard"]
        if extra:
            multi.append({
                "reason": "task_key 硬命中 1 份，另有强命中文档，疑为同一任务重复建档",
                "primary": targets[0],
                "others": extra,
                "action": "以 hard 命中那份为准更新；其余按 rules §10 合并到主文档并标 ⇄ replacedBy",
            })
        return targets, multi
    targets = [m["path"] for m in matches]
    if len(matches) > 1:
        multi.append({
            "reason": f"强命中 {len(matches)} 份，无法自动判定哪份是本体",
            "primary": targets[0],
            "others": targets[1:],
            "action": "向用户确认主文档后再更新，或按 rules §10 合并",
        })
    return targets, multi


def main():
    ap = argparse.ArgumentParser(description="交接文档去重扫描器")
    ap.add_argument("--root", required=True, help="项目工作区绝对路径")
    ap.add_argument("--task-key", default="", help="当前任务 task_key")
    ap.add_argument("--aliases", default="", help="逗号分隔的别名")
    ap.add_argument("--modules", default="", help="逗号分隔的模块目录")
    ap.add_argument("--commits", default="", help="逗号分隔的 commit hash")
    ap.add_argument("--summary", default="", help="当前任务一句话摘要")
    ap.add_argument("--format", choices=["json", "text"], default="json", help="输出格式")
    ap.add_argument("--strict", action="store_true", help="发现重复 key 时退出码非 0")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(json.dumps({"error": f"工作区目录不存在: {root}"}, ensure_ascii=False))
        sys.exit(2)

    current = {
        "task_key": args.task_key,
        "aliases": split_list(args.aliases),
        "modules": split_list(args.modules),
        "commits": split_list(args.commits),
        "summary": args.summary,
    }

    docs = scan(root)

    # 自检：同一 task_key 是否已存在多份文档（禁令"绝对禁止重复"的机器校验）
    key_counts = Counter(norm(d["task_key"]) for d in docs if d["task_key"])
    duplicate_keys = [k for k, c in key_counts.items() if c > 1]
    duplicate_details = []
    for k in duplicate_keys:
        group = [d for d in docs if norm(d["task_key"]) == k]
        duplicate_details.append({
            "task_key": group[0]["task_key"],  # 原始值展示，norm 值只用于匹配
            "paths": [d["path"] for d in group],
            "suggested_keeper": pick_keeper(group).get("path"),
        })

    matches, suspects = [], []
    for doc in docs:
        m = match(current, doc)
        entry = {
            "path": doc["path"],
            "task_key": doc["task_key"],
            "summary": doc["summary"],
            "match_type": m["type"],
            "score": m["score"],
            "reasons": m["reasons"],
        }
        if m["type"] in ("hard", "strong"):
            matches.append(entry)
        elif m["type"] == "weak":
            suspects.append(entry)

    matches.sort(key=lambda e: -e["score"])
    suspects.sort(key=lambda e: -e["score"])

    # 命中多份时不能一视同仁：task_key 硬命中的那份才是本体，其余是「同任务被建了两份」
    # （不同 key 但别名/模块强重合），属于重复建档，不能一起更新，否则同一任务会有两条流水。
    targets, multi_match_warning = resolve_targets(matches)
    if matches:
        verdict = "update"
    elif suspects:
        verdict = "confirm"
        targets = [s["path"] for s in suspects]
    else:
        verdict = "new"
        targets = []

    guidance = {
        "update": "命中同一任务：在原文档执行更新分支，禁止新建。",
        "confirm": "疑似同一任务：向用户确认是更新还是新建，默认更新。",
        "new": "未命中：走新建分支，从模板创建文档。",
    }[verdict]

    result = {
        "root": str(root),
        "current": current,
        "scanned_count": len(docs),
        "duplicate_key_warning": duplicate_details,
        "multi_match_warning": multi_match_warning,
        "all_handoff_docs": docs,
        "matches": matches,
        "suspects": suspects,
        "verdict": verdict,
        "targets": targets,
        "guidance": guidance,
    }

    if args.format == "text":
        lines = [
            f"扫描交接文档 {len(docs)} 份",
            f"判定：{verdict} — {guidance}",
        ]
        if duplicate_details:
            lines.append(f"[警告] 发现 {len(duplicate_details)} 个重复 task_key：")
            for d in duplicate_details:
                lines.append(f"  - {d['task_key']}: {len(d['paths'])} 份")
        for w in multi_match_warning:
            lines.append(f"[警告] {w['reason']}：主文档 {w['primary']}；其余 {', '.join(w['others'])}")
            lines.append(f"        动作：{w['action']}")
        for m in matches:
            lines.append(f"[命中] {m['match_type']} {m['score']}分 {m['path']} ({', '.join(m['reasons'])})")
        for s in suspects:
            lines.append(f"[疑似] {s['match_type']} {s['score']}分 {s['path']} ({', '.join(s['reasons'])})")
        print("\n".join(lines))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))

    if args.strict and duplicate_details:
        sys.exit(3)


if __name__ == "__main__":
    main()
