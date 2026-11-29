#!/usr/bin/env python3
"""
通用课程讲义零 Token 自动质检、跨单元锚点扫描与全书汇总脚本 (engine/audit_and_finalize.py)

全部课程专属参数自动从 `course.yaml` 读取，开新课无需修改本脚本。

功能：
  1. --audit [--unit 05]       ：校验全部或指定单元讲义及 notes/index.md（防破图、正体算子、
                                 跨单元锚点、LaTeX 配对、表格列数一致性、防压缩告警、禁用词、时间戳）
  2. --cross-unit-report       ：扫描全书 <!-- CONTINUES_NEXT --> 与 <!-- BELONGS_TO_PREV --> 接缝
     （兼容 --cross-week-report） [--dump-json /tmp/pairs.json] 导出接缝切片
  3. --export-summary          ：汇总各单元速查表至 notes/<summary_filename>，并打印全局待核实清单

用法示例：
  .venv/bin/python engine/audit_and_finalize.py --audit
  .venv/bin/python engine/audit_and_finalize.py --audit --unit 01
  .venv/bin/python engine/audit_and_finalize.py --audit --cross-unit-report --export-summary
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

ENGINE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = ENGINE_DIR.parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import config_loader  # noqa: E402

NOTES_DIR = PROJECT_ROOT / "notes"
PARTS_DIR = NOTES_DIR / "_parts"
INDEX_PATH = NOTES_DIR / "index.md"

BELONGS_HEADER_PREFIX = "## [待归位：接上一大课未完] "
BELONGS_MARKER = "<!-- BELONGS_TO_PREV -->"
CONTINUES_MARKER = "<!-- CONTINUES_NEXT -->"
CONTINUED_INFO_MARKER = "<!-- CONTINUED_IN_NEXT_UNIT -->"

PROHIBITED_PHRASES = (
    "老师在本段",
    "本段介绍了",
    "此处用某技巧",
    "化简可得",
    "同理可证",
    "略去计算",
    "下节继续",
    "接上节",
    "先休息一会",
    "时间到了",
)


def strip_fenced_code(text: str) -> str:
    """用等行数空白替换围栏代码块，保留原始行号映射。"""
    return re.sub(r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)


def extract_math_spans(text: str) -> list[tuple[int, str]]:
    """提取文档中所有 $...$ 与 $$...$$ 数学片段及其起始行号（忽略代码块）。"""
    spans: list[tuple[int, str]] = []
    cleaned = strip_fenced_code(text)
    pattern = re.compile(r"\$\$(.+?)\$\$|\$([^$\n]+?)\$", flags=re.S)
    for m in pattern.finditer(cleaned):
        line_no = cleaned.count("\n", 0, m.start()) + 1
        expr = m.group(1) if m.group(1) is not None else m.group(2)
        spans.append((line_no, expr))
    return spans


def check_latex_structure(text: str) -> list[str]:
    """检查 $$ 奇偶配对与 \\begin{...}/\\end{...} 环境平衡。"""
    errors: list[str] = []
    cleaned = strip_fenced_code(text)
    # 剔除行内代码避免反引号内示例触发误报
    cleaned_no_inline_code = re.sub(r"`[^`\n]+`", lambda m: " " * len(m.group(0)), cleaned)

    dd_matches = list(re.finditer(r"(?<!\\)\$\$", cleaned_no_inline_code))
    if len(dd_matches) % 2 != 0:
        last_line = cleaned_no_inline_code.count("\n", 0, dd_matches[-1].start()) + 1
        errors.append(f"L{last_line}: 块级公式定界符 `$$` 数量为奇数（共 {len(dd_matches)} 个），疑似未闭合")

    stack: list[tuple[str, int]] = []
    for m in re.finditer(r"\\(begin|end)\{([a-zA-Z*]+)\}", cleaned_no_inline_code):
        kind, env = m.group(1), m.group(2)
        line_no = cleaned_no_inline_code.count("\n", 0, m.start()) + 1
        if kind == "begin":
            stack.append((env, line_no))
        else:
            if not stack:
                errors.append(f"L{line_no}: 多余的 `\\end{{{env}}}`（缺少对应的 `\\begin{{{env}}}`）")
            elif stack[-1][0] != env:
                prev_env, prev_line = stack[-1]
                errors.append(
                    f"L{line_no}: LaTeX 环境嵌套不匹配：期望 `\\end{{{prev_env}}}`（始于 L{prev_line}），实际遇到 `\\end{{{env}}}`"
                )
                stack.pop()
            else:
                stack.pop()
    for env, line_no in stack:
        errors.append(f"L{line_no}: LaTeX 环境 `\\begin{{{env}}}` 未闭合")
    return errors


def _count_table_cols(line: str) -> int:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    # 忽略反斜杠转义的 \|
    cols = re.split(r"(?<!\\)\|", s)
    return len(cols)


def check_pipe_tables(text: str) -> list[str]:
    """检查 Markdown 管道表格各行列数是否一致（拦截裸写 P(A|B) 导致的断列）。"""
    warnings: list[str] = []
    lines = strip_fenced_code(text).splitlines()
    i = 0
    n = len(lines)
    while i < n:
        if (
            lines[i].strip().startswith("|")
            and i + 1 < n
            and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i + 1])
        ):
            expected_cols = _count_table_cols(lines[i])
            j = i + 2
            while j < n and lines[j].strip().startswith("|"):
                actual_cols = _count_table_cols(lines[j])
                if actual_cols != expected_cols:
                    warnings.append(
                        f"L{j + 1}: Markdown 表格列数不一致（表头 {expected_cols} 列，当前行 {actual_cols} 列，请检查公式内是否裸写了 `|`）"
                    )
                j += 1
            i = j
        else:
            i += 1
    return warnings


def audit_unit_file(cfg: dict[str, Any], unit_num: int, path: Path) -> tuple[list[str], list[str], dict[str, Any]]:
    """校验单个单元讲义文件，返回 (errors, warnings, stats)。"""
    errors: list[str] = []
    warnings: list[str] = []
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    stripped_lines = [l.strip() for l in lines]

    domain = cfg["domain"]
    upright_fn_tokens = list(domain.get("upright_tokens") or [])
    standalone_tokens = list(domain.get("standalone_upright_tokens") or [])
    summary_heading = str(domain.get("summary_section_heading", "核心公式速查表"))

    # 1. Markdown 图片路径防破图检查（兼容 alt 含一层嵌套方括号及路径含半角括号且外层用 <...> 包裹）
    img_matches = list(re.finditer(r"!\[(?:[^\[\]]|\[[^\[\]]*\])*\]\((<[^>]+>|[^)]+)\)", text))
    for m in img_matches:
        line_no = text.count("\n", 0, m.start()) + 1
        raw_target = m.group(1).strip()
        if not (raw_target.startswith("<") and raw_target.endswith(">")):
            errors.append(f"L{line_no}: 图片路径未用尖括号 <...> 包裹：{raw_target}")
            rel = raw_target
        else:
            rel = raw_target[1:-1]
        if "../../frames/" in rel:
            errors.append(f"L{line_no}: 未修正为相对 notes/ 的图片路径（仍含 ../../frames/）：{rel}")
        img_file = (path.parent / rel).resolve()
        if not img_file.is_file():
            errors.append(f"L{line_no}: 嵌入图片文件不存在：{rel}")

    # 2. 多字母数学算子/缩写正体统一检查
    for line_no, expr in extract_math_spans(text):
        for tok in upright_fn_tokens:
            pat = r"(?<!\\mathrm\{)(?<!\\text\{)(?<!\\operatorname\{)(?<!\\)\b" + re.escape(tok) + r"(?=\()"
            if re.search(pat, expr):
                errors.append(
                    f"L{line_no}: 数学公式中发现未用 \\mathrm{{...}} 的多字母算子/缩写 `{tok}`：{expr.strip()[:60]}"
                )
        for tok in standalone_tokens:
            pat = r"(?<!\\mathrm\{)(?<!\\text\{)(?<!\\operatorname\{)(?<!\\)\b" + re.escape(tok) + r"\b"
            if re.search(pat, expr):
                errors.append(
                    f"L{line_no}: 数学公式中发现未用 \\mathrm{{...}} 的独立缩写 `{tok}`：{expr.strip()[:60]}"
                )

    # 3. LaTeX 结构配对与表格列数检查
    errors.extend(check_latex_structure(text))
    warnings.extend(check_pipe_tables(text))

    # 4. 跨单元锚点标准化检查
    has_belongs_marker = BELONGS_MARKER in stripped_lines
    has_belongs_header = any(l.startswith(BELONGS_HEADER_PREFIX) for l in lines)
    if has_belongs_marker or has_belongs_header:
        h2_indices = [i for i, l in enumerate(lines) if l.startswith("## ")]
        if not h2_indices or not lines[h2_indices[0]].startswith(BELONGS_HEADER_PREFIX):
            errors.append(f"跨单元待归位块未作为文档的第一个二级标题（{BELONGS_HEADER_PREFIX}...）")
        else:
            first_h2 = h2_indices[0]
            if first_h2 + 1 >= len(lines) or lines[first_h2 + 1].strip() != BELONGS_MARKER:
                errors.append(f"L{first_h2 + 2}: 待归位标题下一行必须独占一行写入 {BELONGS_MARKER}")
            next_h2 = h2_indices[1] if len(h2_indices) > 1 else len(lines)
            if not any(lines[i].strip() == "---" for i in range(first_h2 + 2, next_h2)):
                errors.append("待归位块结束后缺少单独一行的 `---` 分隔线")

    if CONTINUES_MARKER in text and CONTINUES_MARKER not in stripped_lines:
        errors.append(f"{CONTINUES_MARKER} 未独占一行")

    # 5. 文末汇总二级标题检查
    if f"## {summary_heading}" not in stripped_lines:
        errors.append(f"缺少文末统一二级标题 `## {summary_heading}`")
    if "## 待核实清单" not in stripped_lines:
        errors.append("缺少文末统一二级标题 `## 待核实清单`")

    # 6. 禁用跳步/旁白/断层词与残留时间戳检查
    pending_section_start = next((i for i, l in enumerate(stripped_lines) if l == "## 待核实清单"), len(lines))
    for idx, line in enumerate(lines):
        line_no = idx + 1
        for phrase in PROHIBITED_PHRASES:
            if phrase in line:
                warnings.append(f"L{line_no}: 出现疑似禁用词 `{phrase}`")
        if idx < pending_section_start:
            cleaned_line = re.sub(r"\[待核实\s*@\d{2}:\d{2}[^\]]*\]", "", line)
            if re.search(r"\b\d{2}:\d{2}\b", cleaned_line):
                warnings.append(f"L{line_no}: 正文/标题疑似残留时间戳：{cleaned_line.strip()[:60]}")

    # 7. 防压缩软告警：对比对应 _parts 草稿总字节数（允许跨单元归位切走部分，仅在异常缩水 < 55% 时提示）
    if PARTS_DIR.is_dir():
        part_bytes = 0
        for p in PARTS_DIR.glob("*.md"):
            if config_loader.extract_unit_number_from_stem(cfg, p.stem) == unit_num:
                part_bytes += p.stat().st_size
        merged_bytes = len(text.encode("utf-8"))
        if part_bytes > 0 and merged_bytes < part_bytes * 0.55:
            warnings.append(
                f"合订稿体积（{merged_bytes / 1024:.1f} KB）低于对应 _parts 总和（{part_bytes / 1024:.1f} KB）的 55%，"
                f"请确认是否为跨单元归位切出而非意外压缩"
            )

    pending_items = re.findall(r"\[待核实\s*@\d{2}:\d{2}[^\]]*\]", text)
    stats = {
        "unit": unit_num,
        "file": str(path.relative_to(PROJECT_ROOT)),
        "lines": len(lines),
        "bytes": len(text.encode("utf-8")),
        "images": len(img_matches),
        "has_belongs_to_prev": has_belongs_marker,
        "has_continues_next": CONTINUES_MARKER in stripped_lines,
        "has_continued_info": CONTINUED_INFO_MARKER in stripped_lines,
        "pending_count": len(pending_items),
        "pending_items": pending_items,
    }
    return errors, warnings, stats


def audit_index(cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """校验 notes/index.md 是否严格符合 4 列极简总表规范且覆盖全部已有单元。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not INDEX_PATH.is_file():
        return [f"缺少总索引文件：{INDEX_PATH}"], warnings

    lines = [l.rstrip() for l in INDEX_PATH.read_text(encoding="utf-8").splitlines()]
    table_lines = [i for i, l in enumerate(lines) if l.strip().startswith("|")]
    if len(table_lines) < 3:
        errors.append("notes/index.md 缺少合法的 Markdown 表格")
        return errors, warnings

    header_cols = [c.strip() for c in lines[table_lines[0]].strip().strip("|").split("|")]
    if len(header_cols) != 4:
        errors.append(f"notes/index.md 表格列数应为 4 列，当前为 {len(header_cols)} 列：{header_cols}")

    last_table_idx = table_lines[-1]
    trailing = [l for l in lines[last_table_idx + 1 :] if l.strip()]
    if trailing:
        errors.append(f"notes/index.md 表格下方存在冗余内容（共 {len(trailing)} 行），违反极简索引规范")

    linked_files: set[str] = set()
    for i in table_lines[2:]:
        for m in re.finditer(r"\[[^\]]+\]\((\./[^)]+)\)", lines[i]):
            target = (NOTES_DIR / m.group(1)).resolve()
            if not target.is_file():
                errors.append(f"notes/index.md L{i + 1}: 链接目标不存在：{m.group(1)}")
            else:
                linked_files.add(target.name)

    existing_units = config_loader.list_unit_files(cfg, NOTES_DIR)
    for _, path in existing_units:
        if path.name not in linked_files:
            warnings.append(f"notes/index.md 尚未收录已生成的讲义文件：{path.name}")

    return errors, warnings


def extract_section(text: str, heading: str) -> str:
    lines = text.splitlines()
    start = None
    for i, l in enumerate(lines):
        if l.strip() == f"## {heading}":
            start = i + 1
            break
    if start is None:
        return ""
    end = len(lines)
    for i in range(start, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    return "\n".join(lines[start:end]).strip()


def extract_belongs_block(text: str) -> dict[str, Any] | None:
    lines = text.splitlines()
    marker_idx = next((i for i, l in enumerate(lines) if l.strip() == BELONGS_MARKER), None)
    if marker_idx is None:
        return None
    header_idx = marker_idx - 1 if marker_idx > 0 else 0
    sep_idx = next((i for i in range(marker_idx + 1, len(lines)) if lines[i].strip() == "---"), None)
    if sep_idx is None:
        return None
    title = lines[header_idx].replace(BELONGS_HEADER_PREFIX, "").strip()
    body = "\n".join(lines[marker_idx + 1 : sep_idx]).strip()
    return {
        "title": title,
        "start_line": header_idx + 1,
        "end_line": sep_idx + 1,
        "body": body,
    }


def extract_continues_tail(text: str) -> dict[str, Any] | None:
    lines = text.splitlines()
    marker_idx = next((i for i, l in enumerate(lines) if l.strip() == CONTINUES_MARKER), None)
    if marker_idx is None:
        return None
    sec_start = 0
    for i in range(marker_idx - 1, -1, -1):
        if lines[i].startswith("### ") or lines[i].startswith("## "):
            sec_start = i
            break
    return {
        "heading": lines[sec_start].strip(),
        "start_line": sec_start + 1,
        "marker_line": marker_idx + 1,
        "body": "\n".join(lines[sec_start:marker_idx]).strip(),
    }


def run_cross_unit_report(cfg: dict[str, Any], dump_json: Path | None = None) -> int:
    units = dict(config_loader.list_unit_files(cfg, NOTES_DIR))
    unit_label = str(cfg["structure"].get("unit_label", "周"))
    if not units:
        print(f"未在 notes/ 下找到任何成品讲义文件（匹配正则：{cfg['structure']['unit_file_regex']}）。")
        return 0

    course_units = config_loader.discover_all_unit_numbers(cfg, PROJECT_ROOT) or sorted(units)
    prev_of = {course_units[i]: (course_units[i - 1] if i > 0 else None) for i in range(len(course_units))}
    next_of = {
        course_units[i]: (course_units[i + 1] if i + 1 < len(course_units) else None)
        for i in range(len(course_units))
    }

    pairs: list[dict[str, Any]] = []
    orphan_prev: list[dict[str, Any]] = []
    orphan_next: list[dict[str, Any]] = []

    for u in sorted(units):
        text = units[u].read_text(encoding="utf-8")
        belongs = extract_belongs_block(text)
        continues = extract_continues_tail(text)
        pu = prev_of.get(u, u - 1 if u > 1 else None)
        nu = next_of.get(u, u + 1)

        if belongs and (pu is None or pu not in units):
            orphan_prev.append({"unit": u, "missing_prev": pu or (u - 1), "title": belongs["title"]})
        if continues:
            if nu is not None and nu in units:
                next_belongs = extract_belongs_block(units[nu].read_text(encoding="utf-8"))
                if next_belongs:
                    pairs.append(
                        {
                            "prev_unit": u,
                            "prev_file": str(units[u].relative_to(PROJECT_ROOT)),
                            "prev_tail": continues,
                            "next_unit": nu,
                            "next_file": str(units[nu].relative_to(PROJECT_ROOT)),
                            "next_belongs": next_belongs,
                        }
                    )
                else:
                    nu_lbl = config_loader.format_unit_label(cfg, nu)
                    orphan_next.append(
                        {
                            "unit": u,
                            "next_unit": nu,
                            "heading": continues["heading"],
                            "note": f"{nu_lbl}已存在但顶部无 BELONGS_TO_PREV 块（若为自然跨{unit_label}大节续讲，可将标记改为 {CONTINUED_INFO_MARKER}）",
                        }
                    )
            else:
                orphan_next.append({"unit": u, "missing_next": nu or (u + 1), "heading": continues["heading"]})

    print(f"=== 跨{unit_label}衔接扫描报告 ===")
    labels = ", ".join(config_loader.format_unit_label(cfg, u) for u in sorted(units))
    print(f"已扫描数量：{len(units)}（{labels}）")
    print(f"可立即归位配对：{len(pairs)} 对")
    for p in pairs:
        p_lbl = config_loader.format_unit_label(cfg, p["prev_unit"])
        n_lbl = config_loader.format_unit_label(cfg, p["next_unit"])
        print(f"  - {p_lbl}「{p['prev_tail']['heading']}」 <-- 接收 -- {n_lbl}「{p['next_belongs']['title']}」")
    if orphan_prev:
        print(f"等待前一{unit_label}生成的待归位块：{len(orphan_prev)} 处")
        for o in orphan_prev:
            u_lbl = config_loader.format_unit_label(cfg, o["unit"])
            m_lbl = config_loader.format_unit_label(cfg, o["missing_prev"])
            print(f"  - {u_lbl}顶部「{o['title']}」 -> 待{m_lbl}生成后归位")
    if orphan_next:
        print(f"等待后一{unit_label}续接的末尾标记：{len(orphan_next)} 处")
        for o in orphan_next:
            u_lbl = config_loader.format_unit_label(cfg, o["unit"])
            extra = o.get("note") or f"待{config_loader.format_unit_label(cfg, o['missing_next'])}生成"
            print(f"  - {u_lbl}末尾「{o['heading']}」 -> {extra}")

    if dump_json is not None:
        dump_json.parent.mkdir(parents=True, exist_ok=True)
        dump_json.write_text(json.dumps(pairs, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已导出可归位接缝切片至：{dump_json}")

    return 0


def run_export_summary(cfg: dict[str, Any]) -> int:
    units = config_loader.list_unit_files(cfg, NOTES_DIR)
    if not units:
        print("未找到任何成品讲义文件，无法汇总。")
        return 1

    course_title = cfg["course"]["title"]
    instructor = cfg["course"]["instructor"]
    summary_heading = str(cfg["domain"].get("summary_section_heading", "核心公式速查表"))
    summary_filename = str(cfg["domain"].get("summary_filename", "全书核心公式速查.md"))
    summary_path = NOTES_DIR / summary_filename
    unit_label = str(cfg["structure"].get("unit_label", "周"))

    blocks: list[str] = [
        f"# 《{course_title}》（{instructor}）全书{summary_heading.replace('表', '')}手册",
        "",
        f"> 本文档由 `engine/audit_and_finalize.py --export-summary` 自动汇总各{unit_label} `## {summary_heading}` 生成。",
        "",
    ]
    all_pending: list[tuple[int, list[str]]] = []

    for u, path in units:
        text = path.read_text(encoding="utf-8")
        u_lbl = config_loader.format_unit_label(cfg, u)
        sec = extract_section(text, summary_heading)
        if sec:
            blocks.append(f"## {u_lbl}（[完整讲义](./{path.name})）")
            blocks.append("")
            blocks.append(sec)
            blocks.append("")

        pending_sec = extract_section(text, "待核实清单")
        real_items = [
            l.strip()
            for l in pending_sec.splitlines()
            if l.strip() and not l.strip().startswith("无")
        ]
        if real_items:
            all_pending.append((u, real_items))

    summary_path.write_text("\n".join(blocks).rstrip() + "\n", encoding="utf-8")
    print(f"已导出全书速查手册（覆盖 {len(units)} {unit_label}）：{summary_path.relative_to(PROJECT_ROOT)}")

    print("\n=== 全局待核实清单汇总 ===")
    if not all_pending:
        print("无待核实项（全部已清零）。")
    else:
        for u, items in all_pending:
            u_lbl = config_loader.format_unit_label(cfg, u)
            print(f"[{u_lbl}]（{len(items)} 项）")
            for it in items:
                print(f"  {it}")
    return 0


def run_audit(cfg: dict[str, Any], target_unit: str | None = None) -> int:
    target_list = [config_loader.parse_unit_arg(target_unit, cfg)] if target_unit is not None else None
    units = config_loader.list_unit_files(cfg, NOTES_DIR, target_list)
    if not units:
        print("未找到匹配的成品讲义文件。")
        return 1

    unit_label = str(cfg["structure"].get("unit_label", "周"))
    total_errors = 0
    total_warnings = 0

    print(f"=== 《{cfg['course']['title']}》课程讲义自动化质检 ===")
    for u, path in units:
        errs, warns, stats = audit_unit_file(cfg, u, path)
        total_errors += len(errs)
        total_warnings += len(warns)
        status = "PASS" if not errs else "FAIL"
        u_lbl = config_loader.format_unit_label(cfg, u)
        print(
            f"[{status}] {u_lbl} ({stats['lines']} 行, {stats['bytes'] / 1024:.1f} KB, "
            f"嵌图={stats['images']}, 待核实={stats['pending_count']}, "
            f"接上{unit_label}={stats['has_belongs_to_prev']}, 续下{unit_label}={stats['has_continues_next']})"
        )
        for e in errs:
            print(f"  [ERROR] {e}")
        for wrn in warns:
            print(f"  [WARN]  {wrn}")

    idx_errs, idx_warns = audit_index(cfg)
    total_errors += len(idx_errs)
    total_warnings += len(idx_warns)
    print(f"[{'PASS' if not idx_errs else 'FAIL'}] notes/index.md 极简索引规范")
    for e in idx_errs:
        print(f"  [ERROR] {e}")
    for wrn in idx_warns:
        print(f"  [WARN]  {wrn}")

    print(f"\n质检汇总：{len(units)} 份讲义 + index.md | 错误 {total_errors} | 警告 {total_warnings}")
    return 0 if total_errors == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="通用课程讲义质检、跨单元锚点扫描与全书汇总工具。")
    parser.add_argument("--config", type=str, default=None, help="配置文件路径（默认读取根目录 course.yaml）")
    parser.add_argument("--audit", action="store_true", help="运行讲义与索引格式质检（默认动作）")
    parser.add_argument("--unit", "--week", dest="unit", type=str, default=None, help="仅质检指定单元编号（如 01 或 1）")
    parser.add_argument(
        "--cross-unit-report",
        "--cross-week-report",
        dest="cross_unit_report",
        action="store_true",
        help="扫描全书跨单元锚点配对情况",
    )
    parser.add_argument("--dump-json", type=Path, default=None, help="配合 --cross-unit-report 导出接缝切片 JSON")
    parser.add_argument("--export-summary", action="store_true", help="汇总导出全书速查手册与全局待核实清单")
    args = parser.parse_args(argv)

    cfg = config_loader.load_config(PROJECT_ROOT, args.config)
    run_any = args.audit or args.cross_unit_report or args.export_summary
    rc = 0
    if args.audit or not run_any:
        rc = max(rc, run_audit(cfg, args.unit))
    if args.cross_unit_report:
        rc = max(rc, run_cross_unit_report(cfg, args.dump_json))
    if args.export_summary:
        rc = max(rc, run_export_summary(cfg))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
