#!/usr/bin/env python3
"""
统一课程配置加载与通用解析工具 (engine/config_loader.py)

特性：
  1. 优先使用 PyYAML（若当前环境已安装）；否则自动降级至内置零依赖 YAML 子集解析器，
     确保在仅含 Python 标准库的工作流运行环境（run_workflow）与 Python 3.9+ 下同样稳定运行。
  2. 提供通用的中文数字 <-> 整数互转（支持 1~999）、按配置正则解析视频单元/小节编号、
     自动扫描实际存在的课表单元（兼容跳过期中周/假期周）等公共能力。
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "course": {
        "title": "未命名课程",
        "instructor": "授课教师",
        "category": "大学核心课程 · 纯板书无损整理讲义",
        "subtitle": "全课程无损板书整理讲义 · 合订本",
        "preset": "A_blackboard_zh",
    },
    "structure": {
        "unit_label": "周",
        "unit_filename_template": "第{unit:02d}周.md",
        "unit_file_regex": r"^第(\d{2,3})周\.md$",
        "video_unit_regex": r"第([一二三四五六七八九十百]+|\d+)周",
        "video_section_regex": r"第([一二三四五六七八九十百]+|\d+)小?节",
        "caption_lua_pattern": "（(第.-小节)）",
        "unit_zero_pad": 2,
        "sections_per_unit": 3,
    },
    "asr": {
        "language": "zh",
        "model": "mlx-community/whisper-large-v3-turbo",
        "frame_interval": 120,
        "tail_fallback_offsets": [30, 15, 5],
        "initial_prompt": "",
    },
    "domain": {
        "rules_path": ".agent/rules/course-notes.md",
        "upright_tokens": [],
        "standalone_upright_tokens": [],
        "handwriting_notes": [],
        "summary_section_heading": "核心公式速查表",
        "summary_filename": "全书核心公式速查.md",
        "summary_subtitle": "全课程核心公式与结论横向速查汇编",
        "summary_intro": "本速查手册汇总全课程各讲核心定义、定理与公式，便于快速检索与横向对比。",
        "extra_example_keywords": [],
    },
    "book": {
        "output_basename": "课程全书讲义合订本",
        "parts": [],
        "include_summary_appendix": True,
        "positioning": "逐帧核对板书与课堂推导的无损完整讲义（含板书示意图与核心速查）",
    },
}

CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
INT_TO_CN_DIGIT = {0: "零", 1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九"}


def cn_to_int(token: str) -> int | None:
    """将阿拉伯数字或中文数字（支持 1~999）解析为正整数。"""
    s = str(token).strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in CN_DIGITS:
        return CN_DIGITS[s]

    total = 0
    current = 0
    has_unit = False
    for ch in s:
        if ch in CN_DIGITS:
            current = CN_DIGITS[ch]
        elif ch == "十":
            has_unit = True
            total += (current if current != 0 else 1) * 10
            current = 0
        elif ch == "百":
            has_unit = True
            total += (current if current != 0 else 1) * 100
            current = 0
        else:
            return None
    if not has_unit and current == 0:
        return None
    return total + current


def int_to_cn(num: int) -> str:
    """将正整数（1~999）转为标准中文数字。"""
    if num <= 0 or num >= 1000:
        return str(num)
    if num < 10:
        return INT_TO_CN_DIGIT[num]
    if num < 20:
        return "十" + ("" if num == 10 else INT_TO_CN_DIGIT[num % 10])
    if num < 100:
        tens, ones = divmod(num, 10)
        return INT_TO_CN_DIGIT[tens] + "十" + ("" if ones == 0 else INT_TO_CN_DIGIT[ones])
    hundreds, rem = divmod(num, 100)
    prefix = INT_TO_CN_DIGIT[hundreds] + "百"
    if rem == 0:
        return prefix
    if rem < 10:
        return prefix + "零" + INT_TO_CN_DIGIT[rem]
    tens, ones = divmod(rem, 10)
    return prefix + INT_TO_CN_DIGIT[tens] + "十" + ("" if ones == 0 else INT_TO_CN_DIGIT[ones])


# ---- 零依赖 YAML 子集解析器（当运行环境未安装 PyYAML 时自动启用）----


def _strip_inline_comment(s: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for i, ch in enumerate(s):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or s[i - 1].isspace():
                return s[:i].rstrip()
    return s.rstrip()


def _split_inline_list(inner: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    for ch in inner:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == "," and not in_single and not in_double:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(raw: str) -> Any:
    s = _strip_inline_comment(raw).strip()
    if not s:
        return ""
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if s == "[]":
        return []
    if s == "{}":
        return {}
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in _split_inline_list(inner)]
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        out: list[str] = []
        i = 0
        while i < len(inner):
            if inner[i] == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                esc_map = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
                out.append(esc_map.get(nxt, "\\" + nxt))
                i += 2
            else:
                out.append(inner[i])
                i += 1
        return "".join(out)
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _split_key_val(text: str) -> tuple[str, str] | None:
    in_single = False
    in_double = False
    escaped = False
    for i, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ":" and not in_single and not in_double:
            if i + 1 == len(text) or text[i + 1].isspace():
                key = text[:i].strip().strip('"').strip("'")
                val = text[i + 1 :].strip()
                return key, val
    return None


def _parse_yaml_stdlib(text: str) -> dict[str, Any]:
    raw_lines = text.splitlines()
    n = len(raw_lines)

    def next_nonempty(idx: int) -> int:
        while idx < n:
            stripped = raw_lines[idx].strip()
            if stripped and not stripped.startswith("#"):
                return idx
            idx += 1
        return n

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def parse_block_scalar(start_idx: int, parent_indent: int, style: str) -> tuple[str, int]:
        collected: list[str] = []
        idx = start_idx
        block_indent: int | None = None
        while idx < n:
            line = raw_lines[idx]
            if not line.strip():
                collected.append("")
                idx += 1
                continue
            ind = indent_of(line)
            if ind <= parent_indent:
                break
            if block_indent is None:
                block_indent = ind
            collected.append(line[min(block_indent, len(line)) :])
            idx += 1
        while collected and collected[-1] == "":
            collected.pop()
        if style.startswith(">"):
            joined = " ".join(l.strip() for l in collected if l.strip())
        else:
            joined = "\n".join(collected)
        if not style.endswith("-") and joined:
            joined += "\n"
        return joined, idx

    def parse_node(idx: int, min_indent: int) -> tuple[Any, int]:
        idx = next_nonempty(idx)
        if idx >= n:
            return {}, idx
        line = raw_lines[idx]
        cur_indent = indent_of(line)
        if cur_indent < min_indent:
            return None, idx
        stripped = line.lstrip(" ")
        if stripped.startswith("- ") or stripped == "-":
            return parse_list(idx, cur_indent)
        return parse_dict(idx, cur_indent)

    def parse_list(idx: int, list_indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while idx < n:
            idx = next_nonempty(idx)
            if idx >= n:
                break
            line = raw_lines[idx]
            ind = indent_of(line)
            if ind < list_indent:
                break
            if ind > list_indent:
                raise ValueError(f"YAML 列表缩进异常（第 {idx + 1} 行）：{line}")
            stripped = line.lstrip(" ")
            if not (stripped.startswith("- ") or stripped == "-"):
                break
            rest = stripped[1:].lstrip(" ")
            if not rest:
                val, idx = parse_node(idx + 1, list_indent + 1)
                items.append(val)
                continue
            kv = _split_key_val(rest)
            if kv is not None and not (rest.startswith('"') or rest.startswith("'") or rest.startswith("[")):
                k, v_raw = kv
                obj: dict[str, Any] = {}
                if v_raw in ("|", "|-", ">", ">-"):
                    obj[k], idx = parse_block_scalar(idx + 1, list_indent, v_raw)
                elif v_raw == "":
                    obj[k], idx = parse_node(idx + 1, list_indent + 2)
                else:
                    obj[k] = _parse_scalar(v_raw)
                    idx += 1
                # 读取同一个列表项下对齐缩进的其余键值对
                nxt = next_nonempty(idx)
                if nxt < n and indent_of(raw_lines[nxt]) > list_indent:
                    extra, idx = parse_dict(nxt, indent_of(raw_lines[nxt]))
                    obj.update(extra)
                items.append(obj)
            else:
                items.append(_parse_scalar(rest))
                idx += 1
        return items, idx

    def parse_dict(idx: int, dict_indent: int) -> tuple[dict[str, Any], int]:
        result: dict[str, Any] = {}
        while idx < n:
            idx = next_nonempty(idx)
            if idx >= n:
                break
            line = raw_lines[idx]
            ind = indent_of(line)
            if ind < dict_indent:
                break
            if ind > dict_indent:
                raise ValueError(f"YAML 字典缩进异常（第 {idx + 1} 行）：{line}")
            stripped = line.lstrip(" ")
            if stripped.startswith("- "):
                break
            kv = _split_key_val(stripped)
            if kv is None:
                raise ValueError(f"YAML 语法错误（第 {idx + 1} 行）：{line}")
            k, v_raw = kv
            v_clean = _strip_inline_comment(v_raw).strip()
            if v_clean in ("|", "|-", ">", ">-"):
                result[k], idx = parse_block_scalar(idx + 1, dict_indent, v_clean)
            elif v_clean == "":
                nxt = next_nonempty(idx + 1)
                if nxt < n and indent_of(raw_lines[nxt]) > dict_indent:
                    result[k], idx = parse_node(nxt, indent_of(raw_lines[nxt]))
                else:
                    result[k] = None
                    idx += 1
            else:
                result[k] = _parse_scalar(v_raw)
                idx += 1
        return result, idx

    parsed, _ = parse_node(0, 0)
    if not isinstance(parsed, dict):
        raise ValueError("course.yaml 顶层必须为键值对映射结构。")
    return parsed


def parse_yaml_text(text: str) -> dict[str, Any]:
    """解析 YAML 文本：优先 PyYAML，缺失时自动回退至内置零依赖解析器。"""
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            raise ValueError("course.yaml 顶层必须为字典对象。")
        return data
    except ModuleNotFoundError:
        return _parse_yaml_stdlib(text)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        elif v is not None:
            out[k] = copy.deepcopy(v)
    return out


def resolve_config_path(project_root: Path, config_arg: str | Path | None = None) -> Path:
    if config_arg:
        p = Path(config_arg)
        if not p.is_absolute():
            p = project_root / p
        if not p.is_file():
            raise FileNotFoundError(f"未找到指定的配置文件：{p}")
        return p.resolve()

    default_path = project_root / "course.yaml"
    if default_path.is_file():
        return default_path.resolve()

    raise FileNotFoundError(
        f"未在项目根目录找到 {default_path}。\n"
        f"请先复制 course.example.yaml 为 course.yaml 并填写课程信息，"
        f"或把 prompts/01_init_new_course.md 贴进反重力新对话由 Agent 自动生成。"
    )


def load_config(project_root: Path, config_arg: str | Path | None = None) -> dict[str, Any]:
    """加载并合并默认值的完整课程配置字典。"""
    cfg_path = resolve_config_path(project_root, config_arg)
    raw = parse_yaml_text(cfg_path.read_text(encoding="utf-8"))
    merged = _deep_merge(DEFAULT_CONFIG, raw)
    merged["_config_path"] = str(cfg_path)
    merged["_project_root"] = str(project_root.resolve())
    return merged


# ---- 课程单元命名与发现公共方法 ----


def format_unit_number(cfg: dict[str, Any], unit_num: int) -> str:
    pad = int(cfg["structure"].get("unit_zero_pad", 2))
    return f"{unit_num:0{pad}d}"


def format_unit_label(cfg: dict[str, Any], unit_num: int) -> str:
    label = str(cfg["structure"].get("unit_label", "周"))
    return f"第{format_unit_number(cfg, unit_num)}{label}"


def format_unit_filename(cfg: dict[str, Any], unit_num: int) -> str:
    tmpl = str(cfg["structure"].get("unit_filename_template", "第{unit:02d}周.md"))
    return tmpl.format(unit=unit_num)


def parse_unit_arg(raw: Any, cfg: dict[str, Any]) -> int:
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    m = re.search(r"(\d+)", s)
    if m:
        return int(m.group(1))
    pat = cfg["structure"].get("video_unit_regex")
    if pat:
        m2 = re.search(pat, s)
        if m2:
            for g in m2.groups():
                if g:
                    val = cn_to_int(g)
                    if val is not None:
                        return val
    val = cn_to_int(s)
    if val is not None:
        return val
    raise ValueError(f"无法解析课程单元编号：{raw!r}")


def extract_unit_number_from_stem(cfg: dict[str, Any], stem: str) -> int | None:
    pat = str(cfg["structure"].get("video_unit_regex", "")).strip()
    if not pat:
        return None
    m = re.search(pat, stem)
    if not m:
        return None
    for g in m.groups():
        if g:
            return cn_to_int(g)
    return None


def extract_section_order_from_stem(cfg: dict[str, Any], stem: str) -> int:
    pat = str(cfg["structure"].get("video_section_regex", "")).strip()
    if not pat:
        return 0
    m = re.search(pat, stem)
    if not m:
        return 999
    for g in m.groups():
        if g:
            val = cn_to_int(g)
            if val is not None:
                return val
    return 999


def list_unit_files(
    cfg: dict[str, Any],
    notes_dir: Path,
    target_units: list[int] | None = None,
) -> list[tuple[int, Path]]:
    """按编号升序列出 notes/ 下所有符合 unit_file_regex 的成品讲义。"""
    items: list[tuple[int, Path]] = []
    if not notes_dir.is_dir():
        return items
    file_re = re.compile(str(cfg["structure"]["unit_file_regex"]))
    target_set = set(target_units) if target_units is not None else None
    for p in notes_dir.iterdir():
        if not p.is_file():
            continue
        m = file_re.match(p.name)
        if not m:
            continue
        unit_num = int(m.group(1))
        if target_set is not None and unit_num not in target_set:
            continue
        items.append((unit_num, p))
    return sorted(items, key=lambda x: x[0])


def discover_all_unit_numbers(cfg: dict[str, Any], project_root: Path) -> list[int]:
    """扫描 videos/、transcripts/、notes/ 获取实际存在的课程单元编号列表（自动跳过缺失周/讲）。"""
    found: set[int] = set()
    for folder in (project_root / "videos", project_root / "transcripts"):
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            if not p.is_file() or p.name.startswith("."):
                continue
            u = extract_unit_number_from_stem(cfg, p.stem)
            if u is not None:
                found.add(u)
    for u, _ in list_unit_files(cfg, project_root / "notes"):
        found.add(u)
    return sorted(found)


def adjacent_units(cfg: dict[str, Any], project_root: Path, unit_num: int) -> tuple[int | None, int | None]:
    units = discover_all_unit_numbers(cfg, project_root)
    if unit_num not in units:
        units = sorted(set(units) | {unit_num})
    idx = units.index(unit_num)
    prev_u = units[idx - 1] if idx > 0 else None
    next_u = units[idx + 1] if idx + 1 < len(units) else None
    return prev_u, next_u


if __name__ == "__main__":
    import json
    import sys

    root = Path(__file__).resolve().parent.parent
    cfg_arg = sys.argv[1] if len(sys.argv) > 1 else None
    cfg = load_config(root, cfg_arg)
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
