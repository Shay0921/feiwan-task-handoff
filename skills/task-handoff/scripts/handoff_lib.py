#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交接文档脚本公共库：frontmatter 解析、文档识别、指纹匹配。

scan_handoffs.py 与 lint_handoff.py 共用本模块，避免两套解析/匹配逻辑各自漂移。
这是被 import 的库，不是命令行入口。
"""

import datetime
import re

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False

# 交接文档识别：唯一判据是 frontmatter handoff: true；文件名只用于排除技能自带的模板。
# 注意：不能「文件名含『模板』就排除」——真实文档叫「handoff-交接文档-模板页改造.md」时
# 会被静默跳过，scan/lint 都看不见它（假阴性）。只认「以模板名开头」这一种。
TEMPLATE_RE = re.compile(r"^(handoff[-_]?)?(template|模板)", re.I)
# 两脚本共用的排除目录，避免扫描口径漂移
EXCLUDE_DIRS = {".git", "node_modules", ".venv", "__pycache__", "dist"}


def is_template_name(filename):
    """文件名是否就是技能自带的模板（而非正文里提到「模板」二字）。"""
    return bool(TEMPLATE_RE.match(filename))


def strip_inline_comment(value):
    """剥掉行尾注释。按 YAML 语义：**不在引号内**、且 `#` 前是空白或行首，才是注释起点。

    用逐字符扫描而不是正则，是因为正则无法知道 `#` 是否落在引号里。曾经用过
    `re.search(r"\\s#")`，它会把 `["a # b", "c"]` 从中间截断成 `'["a'`——数组退化成
    字符串、别名匹配全部失配，且不报任何错。扫描器同时覆盖行内数组与多行列表项。

    **为什么兜底解析必须自己剥**：装了 PyYAML 时 `yaml.safe_load` 天然处理注释，
    没装时却会把注释算进值里——同一份文档在两台机器上判定不同，这是比解析报错
    更难查的 bug。具体后果（实测）：`handoff: true  # 备注` → 值变成
    "true  # 备注" → `is_handoff_file` 判 False → **整份文档被 scan/lint 静默忽略**；
    `modules: ["a"]  # 备注` → 退化成字符串 → 模块匹配全部失配。
    """
    if not value:
        return value
    in_single = in_double = False
    for i, ch in enumerate(value):
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or value[i - 1].isspace():
                return value[:i].rstrip()
    return value


def normalize_value(v):
    """把 PyYAML 的解析结果归一成「与兜底解析同型」：字符串 / 字符串列表。

    **为什么必须做**：`yaml.safe_load` 会做类型推断，`created: 2026-12-13` 解析成
    `datetime.date`、`version: 3` 解析成 `int`、`handoff: true` 解析成 `bool`。
    后果是实测过的崩溃：`scan_handoffs.py --format json` 走到 `json.dumps` 抛
    `TypeError: Object of type date is not JSON serializable`，退出码 1——
    **装过 PyYAML 的机器上，去重步骤直接不可用**（SKILL 步骤 2 强制要跑）。
    兜底解析则天然全是字符串，所以两条路径必须在这一层对齐。
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat()
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return [normalize_value(x) for x in v]
    if isinstance(v, dict):
        return {str(k): normalize_value(x) for k, x in v.items()}
    return str(v)


def parse_frontmatter(text):
    """解析 frontmatter。优先 PyYAML（支持标准多行列表）；无依赖时退回简易解析。
    两条路径对行尾注释的处理、以及返回值类型都必须一致，见 strip_inline_comment
    与 normalize_value 的说明。"""
    if text.startswith("\ufeff"):        # 兜底：调用方若已用 utf-8-sig 读则不会有
        text = text[1:]
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    block = text[3:end]
    if HAS_YAML:
        try:
            parsed = yaml.safe_load(block)
            # safe_load 可能返回 list/str/scalar（如 "---\n- a\n- b"），
            # 此时 or {} 不生效，后续 fm.get 会 AttributeError。只接受 dict。
            if isinstance(parsed, dict):
                return {str(k): normalize_value(v) for k, v in parsed.items()}
            return {}
        except Exception:
            pass
    # 兜底简易解析：支持 key: value、行内数组、多行列表、块标量（| 与 >）
    data = {}
    current_list_key = None
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        i += 1
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key:
            item = strip_inline_comment(stripped[2:].strip()).strip().strip('"').strip("'")
            data.setdefault(current_list_key, []).append(item)
            continue
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        # 先剥注释、再去引号：顺序反了会把 `"a # b"` 里的 # 当注释剥掉
        value = strip_inline_comment(value.strip()).strip().strip('"').strip("'")
        if value in ("|", ">", "|-", ">-", "|+", ">+"):
            # 块标量：后续「缩进行或空行」都属于该值，直到出现顶格的非空行。
            # 不支持的话会解析成字面量 '|'——PyYAML 给多行文本，两条路径不一致，
            # 后果是 task_summary 匹配不到旧文档 → 去重建议新建 → 重复建档。
            parts = []
            while i < len(lines):
                nxt = lines[i]
                if nxt.strip() and not nxt.startswith((" ", "\t")):
                    break
                if nxt.strip():
                    parts.append(nxt.strip())
                i += 1
            if value.startswith("|"):
                data[key] = "\n".join(parts)
            else:                        # > 折叠块：行间以空格连接
                data[key] = " ".join(parts)
            current_list_key = None
            continue
        if value:
            current_list_key = None
            if value.startswith("[") and value.endswith("]"):
                data[key] = [v.strip().strip('"').strip("'") for v in value[1:-1].split(",") if v.strip()]
            else:
                data[key] = value
        else:
            current_list_key = key
            data[key] = []
    return data


def is_handoff_file(path, fm):
    """判断是否交接文档实例（scan/lint 共用口径）。"""
    if is_template_name(path.name):
        return False
    return str(fm.get("handoff", "")).strip().lower() == "true"


def iter_handoff_docs(root):
    """遍历工作区，产出 (path, text, fm) —— scan 与 lint 唯一的文档收集口径。

    收集五步（顺序即口径，改这里等于同时改两个脚本）：
    rglob *.md → 排除 EXCLUDE_DIRS → 读文本 → 解析 frontmatter → 只留 handoff: true。
    返回 text 与 fm 是为了让调用方不必二次读盘/二次解析——lint 曾经因此把每个文件
    读了两遍、frontmatter 解析了两遍。
    """
    for path in sorted(root.rglob("*.md")):
        if {p.lower() for p in path.parts} & EXCLUDE_DIRS:
            continue
        try:
            # utf-8-sig 而非 utf-8：记事本存「UTF-8」默认带 BOM，BOM 会让
            # text.startswith("---") 判 False → 整份文档被静默忽略（实测 0 份）。
            # utf-8-sig 对无 BOM 的文件行为不变，所以统一用它。
            text = path.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        fm = parse_frontmatter(text)
        if is_handoff_file(path, fm):
            yield path, text, fm


def norm(s):
    """归一化：去空白/下划线/连字符/斜杠，用于字符串比较。"""
    return re.sub(r"[\s_\-/\\]+", "", str(s)).lower()


def path_norm(p):
    """路径规范化：保留层级、统一斜杠、去空段，用于前缀关系判断。"""
    return "/".join(x for x in str(p).lower().replace("\\", "/").split("/") if x)


def module_match(a, b):
    """模块匹配：相等或父子路径关系（同级不同子目录不命中）。"""
    na, nb = path_norm(a), path_norm(b)
    if not na or not nb:
        return False
    return na == nb or na.startswith(nb + "/") or nb.startswith(na + "/")


def alias_match(a, b):
    """别名匹配：相等或子串包含；单字别名只做等值，避免匹配一切。"""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if len(na) < 2 or len(nb) < 2:
        return na == nb
    return na == nb or na in nb or nb in na


def dedupe_substr(names):
    """对命中集合去子串：保留较长的，"归一"命中"归一化"只算一个。"""
    kept = []
    for n in sorted(set(names), key=len, reverse=True):
        if not any(n in k for k in kept):
            kept.append(n)
    return kept


def commit_match(a, b):
    """commit 前缀匹配：长短写都算命中（至少 7 位）。"""
    a, b = norm(a), norm(b)
    if len(a) < 7 or len(b) < 7:
        return a == b
    return a.startswith(b) or b.startswith(a)
