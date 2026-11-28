#!/usr/bin/env python3
r"""
通用课程讲义 LaTeX (.tex) 与 PDF 零 Token 自动编译引擎 (engine/build_pdf.py)

以 notes/ 下的 Markdown 讲义为唯一真源，自动读取 `course.yaml` 注入课程标题、教师、
页眉、分篇结构与过滤器规则，经 Pandoc + engine/latex/filters.lua + engine/latex/template.tex
生成干净可编辑的 latex/*.tex 与教材级 pdf/*.pdf 成品。

常用命令：
  .venv/bin/python engine/build_pdf.py --unit 01                 # 编译单个单元样张（兼容 --week）
  .venv/bin/python engine/build_pdf.py --units 01 02             # 编译指定多个单元（兼容 --weeks）
  .venv/bin/python engine/build_pdf.py --all                     # 并发编译全部已有单元 PDF
  .venv/bin/python engine/build_pdf.py --summary                 # 编译全书速查独立手册 PDF
  .venv/bin/python engine/build_pdf.py --book                    # 编译全书合订本 PDF（封面/分篇/目录/附录）
  .venv/bin/python engine/build_pdf.py --all --summary --book    # 一键全部生成
  .venv/bin/python engine/build_pdf.py --unit 01 --tex-only      # 仅生成 .tex 不调用 xelatex
  .venv/bin/python engine/build_pdf.py --book --strict           # 严格模式：存在缺字或严重溢出则返回非零退出码
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

ENGINE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = ENGINE_DIR.parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import config_loader  # noqa: E402

NOTES_DIR = PROJECT_ROOT / "notes"
LATEX_DIR = PROJECT_ROOT / "latex"
PDF_DIR = PROJECT_ROOT / "pdf"
TEMPLATE_PATH = ENGINE_DIR / "latex" / "template.tex"
FILTER_PATH = ENGINE_DIR / "latex" / "filters.lua"

ANCHOR_COMMENT_RE = re.compile(
    r"^\s*<!--\s*(?:BELONGS_TO_PREV|CONTINUES_NEXT|CONTINUED_IN_NEXT_UNIT)\s*-->\s*$",
    re.M,
)


def find_pandoc() -> Path:
    for cand in (
        shutil.which("pandoc"),
        "/opt/homebrew/bin/pandoc",
        "/usr/local/bin/pandoc",
        "/usr/bin/pandoc",
    ):
        if cand and Path(cand).is_file():
            return Path(cand)
    raise FileNotFoundError("未找到 pandoc，请先安装（macOS: brew install pandoc；Linux: apt/dnf install pandoc）。")


def find_xelatex() -> Path:
    candidates: list[Path] = []

    home_tl = Path.home() / "Library" / "texlive"
    try:
        if home_tl.is_dir():
            for p in sorted(home_tl.glob("*/bin/*/xelatex"), reverse=True):
                candidates.append(p)
    except PermissionError:
        pass

    for extra in (
        Path("/Library/TeX/texbin/xelatex"),
        Path("/usr/local/texlive/2026/bin/universal-darwin/xelatex"),
        Path("/usr/local/texlive/2025/bin/universal-darwin/xelatex"),
        Path("/usr/bin/xelatex"),
    ):
        candidates.append(extra)

    which_xe = shutil.which("xelatex")
    if which_xe:
        candidates.append(Path(which_xe))

    for c in candidates:
        try:
            if c.is_file():
                return c
        except PermissionError:
            continue
    raise FileNotFoundError("未找到 xelatex，请确认已安装 TeX Live / MacTeX 并确保 xelatex 在 PATH 中。")


def strip_empty_pending_section(md_text: str) -> str:
    """若文末 ## 待核实清单 仅为“无...”，自动省略以保持 PDF 清爽。"""
    m = re.search(r"\n(?:---\s*\n+)?##\s+待核实清单\s*\n(.*)$", md_text, flags=re.S)
    if not m:
        return md_text
    body = m.group(1).strip()
    if body.startswith("无"):
        return md_text[: m.start()].rstrip() + "\n"
    return md_text


def extract_h1_title(md_text: str, fallback: str) -> tuple[str, str]:
    lines = md_text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "":
            continue
        if line.startswith("# "):
            title = line[2:].strip()
            rest = "\n".join(lines[i + 1 :]).lstrip("\n")
            return title, rest
        break
    return fallback, md_text


def clean_markdown_common(md_text: str) -> str:
    return ANCHOR_COMMENT_RE.sub("", md_text)


def common_course_vars(cfg: dict[str, Any]) -> dict[str, str]:
    course = cfg["course"]
    book = cfg["book"]
    title = str(course["title"])
    instructor = str(course["instructor"])
    return {
        "coursename": title,
        "instructor": instructor,
        "coursecategory": str(course.get("category", "大学核心课程 · 无损整理讲义")),
        "headerleft": f"《{title}》课程讲义（{instructor}）",
        "pdfauthor": f"{instructor}（课程讲授） / 课堂无损板书讲义",
        "pdfsubject": f"{title}课程讲义",
        "positioning": str(book.get("positioning", "逐帧核对板书与课堂推导的无损完整讲义")),
    }


def common_filter_metadata(cfg: dict[str, Any]) -> dict[str, str]:
    meta: dict[str, str] = {}
    cap_pat = str(cfg["structure"].get("caption_lua_pattern", "")).strip()
    if cap_pat:
        meta["captionpattern"] = cap_pat
    extra_keys = [str(k).strip() for k in (cfg["domain"].get("extra_example_keywords") or []) if str(k).strip()]
    if extra_keys:
        meta["extraexamplekeys"] = ",".join(extra_keys)
    return meta


def run_pandoc(
    pandoc_bin: Path,
    md_content: str,
    tex_out: Path,
    variables: dict[str, str],
    metadata: dict[str, str],
    *,
    book_mode: bool = False,
    include_toc: bool = True,
) -> None:
    cmd = [
        str(pandoc_bin),
        "-f",
        "markdown+tex_math_dollars+pipe_tables+raw_tex+fenced_code_blocks+strikeout+lists_without_preceding_blankline-smart",
        "-t",
        "latex",
        "--standalone",
        f"--template={TEMPLATE_PATH}",
        f"--lua-filter={FILTER_PATH}",
        "--wrap=none",
    ]
    if book_mode:
        cmd.append("--top-level-division=chapter")
    else:
        cmd.append("--shift-heading-level-by=-1")
        if include_toc:
            cmd.extend(["-V", "toc=true"])

    for k, v in variables.items():
        if v is not None and v != "":
            cmd.extend(["-V", f"{k}={v}"])
    for k, v in metadata.items():
        if v is not None and v != "":
            cmd.extend(["-M", f"{k}={v}"])

    cmd.extend(["-o", str(tex_out)])

    proc = subprocess.run(
        cmd,
        input=md_content,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Pandoc 转换失败 ({tex_out.name})，退出码 {proc.returncode}:\n{proc.stderr}")


def parse_xelatex_log(log_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "pages": None,
        "missing_chars": [],
        "overfull_severe": 0,
        "overfull_max_pt": 0.0,
        "overfull_locations": [],
        "needs_rerun": False,
    }
    if not log_path.is_file():
        return info
    text = log_path.read_text(encoding="utf-8", errors="replace")
    unwrapped = re.sub(r"\n", "", text)
    m_pages = re.search(r"Output written on .+?\((\d+)\s+pages?", unwrapped)
    if m_pages:
        info["pages"] = int(m_pages.group(1))
    info["missing_chars"] = re.findall(r"Missing character:.*", text)
    for m in re.finditer(r"Overfull \\hbox \(([0-9.]+)pt too wide\)[^\n]*", text):
        pt = float(m.group(1))
        if pt > info["overfull_max_pt"]:
            info["overfull_max_pt"] = pt
        if pt >= 15.0:
            info["overfull_severe"] += 1
            info["overfull_locations"].append(m.group(0).strip())
    if re.search(
        r"Rerun to get|Label\(s\) may have changed|Table widths have changed|bookmark.*Rerun",
        text,
    ):
        info["needs_rerun"] = True
    return info


def compile_xelatex(
    xelatex_bin: Path,
    tex_path: Path,
    pdf_out: Path,
    *,
    min_passes: int = 2,
    max_passes: int = 4,
) -> dict[str, Any]:
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PATH"] = f"{xelatex_bin.parent}{os.pathsep}{env.get('PATH', '')}"

    with tempfile.TemporaryDirectory(prefix="xelatex_build_") as tmpdir_str:
        tmpdir = Path(tmpdir_str)
        cmd = [
            str(xelatex_bin),
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-file-line-error",
            f"-output-directory={tmpdir}",
            tex_path.name,
        ]
        log_stats: dict[str, Any] = {}
        log_file = tmpdir / f"{tex_path.stem}.log"
        for run_idx in range(1, max_passes + 1):
            proc = subprocess.run(
                cmd,
                cwd=str(LATEX_DIR),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0:
                tail = ""
                if log_file.is_file():
                    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    err_lines = [
                        l for l in lines if l.startswith("!") or ": error" in l or "LaTeX Error" in l or ".tex:" in l
                    ]
                    tail = "\n".join(err_lines[-25:] if err_lines else lines[-40:])
                else:
                    tail = (proc.stdout or "")[-2000:] + "\n" + (proc.stderr or "")[-1000:]
                raise RuntimeError(f"XeLaTeX 第 {run_idx} 遍编译失败 ({tex_path.name})：\n{tail}")
            log_stats = parse_xelatex_log(log_file)
            if run_idx >= min_passes and not log_stats.get("needs_rerun"):
                break

        built_pdf = tmpdir / f"{tex_path.stem}.pdf"
        if not built_pdf.is_file():
            raise RuntimeError(f"未生成预期 PDF：{built_pdf}")
        tmp_dst = pdf_out.with_suffix(".pdf.tmp")
        shutil.copy2(built_pdf, tmp_dst)
        tmp_dst.replace(pdf_out)
        log_stats["pdf_bytes"] = pdf_out.stat().st_size
        return log_stats


def build_single_unit(
    cfg: dict[str, Any],
    unit_num: int,
    md_path: Path,
    pandoc_bin: Path,
    xelatex_bin: Path | None,
    *,
    tex_only: bool = False,
    include_toc: bool = True,
) -> dict[str, Any]:
    t0 = time.monotonic()
    u_lbl = config_loader.format_unit_label(cfg, unit_num)
    raw = strip_empty_pending_section(clean_markdown_common(md_path.read_text(encoding="utf-8")))
    title, body = extract_h1_title(raw, u_lbl)

    stem = md_path.stem
    tex_path = LATEX_DIR / f"{stem}.tex"
    pdf_path = PDF_DIR / f"{stem}.pdf"

    variables = {
        **common_course_vars(cfg),
        "title": title,
        "pdftitle": f"{cfg['course']['title']} - {title}",
        "header-right": title,
        "docbadge": f"完整大课讲义 · {u_lbl}",
    }
    run_pandoc(
        pandoc_bin,
        body,
        tex_path,
        variables,
        common_filter_metadata(cfg),
        book_mode=False,
        include_toc=include_toc,
    )

    stats: dict[str, Any] = {
        "target": u_lbl,
        "tex": str(tex_path.relative_to(PROJECT_ROOT)),
        "pdf": None,
        "elapsed": 0.0,
    }
    if not tex_only:
        assert xelatex_bin is not None
        log_stats = compile_xelatex(xelatex_bin, tex_path, pdf_path, min_passes=2, max_passes=4)
        stats["pdf"] = str(pdf_path.relative_to(PROJECT_ROOT))
        stats.update(log_stats)

    stats["elapsed"] = round(time.monotonic() - t0, 2)
    return stats


def prepare_summary_markdown(cfg: dict[str, Any], summary_md: Path, unit_titles: dict[int, str]) -> str:
    raw = summary_md.read_text(encoding="utf-8")
    _, body = extract_h1_title(raw, "全书核心速查手册")
    unit_label = re.escape(str(cfg["structure"].get("unit_label", "周")))

    def repl_heading(m: re.Match) -> str:
        u = int(m.group(1))
        full = unit_titles.get(u)
        return f"## {full}" if full else f"## {config_loader.format_unit_label(cfg, u)}"

    body = re.sub(
        rf"^##\s+第(\d+){unit_label}（\[[^\]]+\]\([^)]+\)）\s*$",
        repl_heading,
        body,
        flags=re.M,
    )
    intro = str(cfg["domain"].get("summary_intro", "本速查手册汇总全课程各讲核心内容，便于快速检索与对比。"))
    body = re.sub(
        r"^>\s*本文档由\s*`[^`]+audit_and_finalize\.py --export-summary`\s*自动汇总[^\n]*\n?",
        f"> **手册说明**：{intro}\n",
        body,
        flags=re.M,
    )
    return body


def build_summary_pdf(
    cfg: dict[str, Any],
    pandoc_bin: Path,
    xelatex_bin: Path | None,
    *,
    tex_only: bool = False,
    include_toc: bool = True,
) -> dict[str, Any]:
    summary_filename = str(cfg["domain"].get("summary_filename", "全书核心公式速查.md"))
    summary_md = NOTES_DIR / summary_filename
    if not summary_md.is_file():
        raise FileNotFoundError(
            f"未找到 {summary_md}，请先运行 engine/audit_and_finalize.py --export-summary。"
        )
    t0 = time.monotonic()
    unit_titles: dict[int, str] = {}
    for u, p in config_loader.list_unit_files(cfg, NOTES_DIR):
        t, _ = extract_h1_title(p.read_text(encoding="utf-8"), config_loader.format_unit_label(cfg, u))
        unit_titles[u] = t

    body = prepare_summary_markdown(cfg, summary_md, unit_titles)
    stem = summary_md.stem
    tex_path = LATEX_DIR / f"{stem}.tex"
    pdf_path = PDF_DIR / f"{stem}.pdf"
    heading_title = f"{stem}手册" if not stem.endswith("手册") else stem

    variables = {
        **common_course_vars(cfg),
        "title": heading_title,
        "subtitle": str(cfg["domain"].get("summary_subtitle", "全课程核心结论与公式速查汇编")),
        "pdftitle": f"{cfg['course']['title']} - {heading_title}",
        "header-right": heading_title,
        "docbadge": "全书速查手册",
        "tocname": "速查目录",
    }
    run_pandoc(
        pandoc_bin,
        body,
        tex_path,
        variables,
        common_filter_metadata(cfg),
        book_mode=False,
        include_toc=include_toc,
    )

    stats: dict[str, Any] = {
        "target": stem,
        "tex": str(tex_path.relative_to(PROJECT_ROOT)),
        "pdf": None,
        "elapsed": 0.0,
    }
    if not tex_only:
        assert xelatex_bin is not None
        log_stats = compile_xelatex(xelatex_bin, tex_path, pdf_path, min_passes=2, max_passes=4)
        stats["pdf"] = str(pdf_path.relative_to(PROJECT_ROOT))
        stats.update(log_stats)
    stats["elapsed"] = round(time.monotonic() - t0, 2)
    return stats


def build_book_pdf(
    cfg: dict[str, Any],
    pandoc_bin: Path,
    xelatex_bin: Path | None,
    *,
    tex_only: bool = False,
) -> dict[str, Any]:
    units = config_loader.list_unit_files(cfg, NOTES_DIR)
    if not units:
        raise FileNotFoundError("未在 notes/ 下找到任何成品讲义 Markdown 文件。")

    t0 = time.monotonic()
    chunks: list[str] = []
    unit_titles: dict[int, str] = {}

    book_parts = sorted(
        (cfg["book"].get("parts") or []),
        key=lambda item: int(item.get("start_unit", 1)),
    )
    inserted_parts: set[int] = set()

    for u, p in units:
        raw = strip_empty_pending_section(clean_markdown_common(p.read_text(encoding="utf-8")))
        title, _ = extract_h1_title(raw, config_loader.format_unit_label(cfg, u))
        unit_titles[u] = title

        for idx, part in enumerate(book_parts):
            start_u = int(part.get("start_unit", 1))
            if u >= start_u and idx not in inserted_parts:
                part_title = str(part.get("title", f"第{idx + 1}篇"))
                chunks.append(f"\n\\part{{{part_title}}}\n")
                inserted_parts.add(idx)

        chunks.append(raw.strip() + "\n")

    summary_filename = str(cfg["domain"].get("summary_filename", "全书核心公式速查.md"))
    summary_md = NOTES_DIR / summary_filename
    if cfg["book"].get("include_summary_appendix", True) and summary_md.is_file():
        app_body = prepare_summary_markdown(cfg, summary_md, unit_titles)
        chunks.append(f"\n\\appendix\n\n# 附录：{summary_md.stem}\n\n" + app_body.strip() + "\n")

    combined_md = "\n\n".join(chunks)
    out_base = str(cfg["book"].get("output_basename", f"{cfg['course']['title']}_全书讲义合订本"))
    tex_path = LATEX_DIR / f"{out_base}.tex"
    pdf_path = PDF_DIR / f"{out_base}.pdf"

    unit_nums = [u for u, _ in units]
    unit_label = str(cfg["structure"].get("unit_label", "周"))
    first_lbl = config_loader.format_unit_label(cfg, unit_nums[0])
    last_lbl = config_loader.format_unit_label(cfg, unit_nums[-1])
    coverage = f"共 {len(unit_nums)} {unit_label}完整讲义（{first_lbl} — {last_lbl}，按实际课表编排）"

    variables = {
        **common_course_vars(cfg),
        "bookmode": "true",
        "pdftitle": f"{cfg['course']['title']}（{cfg['course']['instructor']}）完整课程讲义合订本",
        "subtitle": str(cfg["course"].get("subtitle", "全课程无损板书整理讲义 · 合订本")),
        "coverage": coverage,
    }
    run_pandoc(
        pandoc_bin,
        combined_md,
        tex_path,
        variables,
        common_filter_metadata(cfg),
        book_mode=True,
        include_toc=True,
    )

    stats: dict[str, Any] = {
        "target": out_base,
        "tex": str(tex_path.relative_to(PROJECT_ROOT)),
        "pdf": None,
        "elapsed": 0.0,
    }
    if not tex_only:
        assert xelatex_bin is not None
        log_stats = compile_xelatex(xelatex_bin, tex_path, pdf_path, min_passes=3, max_passes=4)
        stats["pdf"] = str(pdf_path.relative_to(PROJECT_ROOT))
        stats.update(log_stats)
    stats["elapsed"] = round(time.monotonic() - t0, 2)
    return stats


def format_result_line(res: dict[str, Any]) -> str:
    if res.get("pdf") is None:
        return f"[OK] {res['target']} -> {res['tex']} (仅生成 TeX, {res['elapsed']}s)"
    size_kb = res.get("pdf_bytes", 0) / 1024.0
    size_str = f"{size_kb / 1024:.2f} MB" if size_kb >= 1024 else f"{size_kb:.0f} KB"
    pages = res.get("pages")
    pages_str = f"{pages} 页" if pages is not None else "? 页"
    miss = len(res.get("missing_chars") or [])
    ovf = res.get("overfull_severe", 0)
    max_pt = res.get("overfull_max_pt", 0.0)
    warn_bits = []
    if miss > 0:
        warn_bits.append(f"缺字={miss}")
    if ovf > 0:
        warn_bits.append(f"严重溢出(>=15pt)={ovf}, max={max_pt:.1f}pt")
    tail = f" | {' / '.join(warn_bits)}" if warn_bits else " | 0 缺字, 0 严重溢出"
    return f"[OK] {res['target']} -> {res['pdf']} ({pages_str}, {size_str}, {res['elapsed']}s){tail}"


def has_strict_issue(res: dict[str, Any]) -> bool:
    return bool(res.get("missing_chars")) or int(res.get("overfull_severe", 0)) > 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="将 notes/ 讲义自动编译为 LaTeX (.tex) 与 PDF")
    parser.add_argument("--config", type=str, default=None, help="配置文件路径（默认读取根目录 course.yaml）")
    parser.add_argument("--unit", "--week", dest="unit", type=int, help="编译指定单个单元（如 --unit 1）")
    parser.add_argument("--units", "--weeks", dest="units", type=int, nargs="+", help="编译指定多个单元")
    parser.add_argument("--all", action="store_true", help="并发编译全部已有单单元 PDF")
    parser.add_argument("--summary", action="store_true", help="编译全书速查独立手册 PDF")
    parser.add_argument("--book", action="store_true", help="编译全书合订本 PDF")
    parser.add_argument("--tex-only", action="store_true", help="仅生成 .tex 源码，不运行 xelatex")
    parser.add_argument("--no-toc", action="store_true", help="单单元/速查模式不插入页首目录")
    parser.add_argument("--strict", action="store_true", help="严格门禁：若存在缺字或 >=15pt 溢出则返回非零退出码")
    parser.add_argument("--workers", type=int, default=4, help="--all 并发编译线程数（默认 4）")
    args = parser.parse_args(argv)

    if not any((args.unit is not None, args.units, args.all, args.summary, args.book)):
        parser.print_help()
        return 2

    cfg = config_loader.load_config(PROJECT_ROOT, args.config)
    LATEX_DIR.mkdir(parents=True, exist_ok=True)
    pandoc_bin = find_pandoc()
    xelatex_bin = None if args.tex_only else find_xelatex()
    include_toc = not args.no_toc

    target_units: list[int] = []
    if args.unit is not None:
        target_units.append(args.unit)
    if args.units:
        target_units.extend(args.units)

    exit_code = 0
    unit_jobs: list[tuple[int, Path]] = []
    if args.all:
        unit_jobs = config_loader.list_unit_files(cfg, NOTES_DIR)
    elif target_units:
        unit_jobs = config_loader.list_unit_files(cfg, NOTES_DIR, target_units)
        found = {u for u, _ in unit_jobs}
        missing = sorted(set(target_units) - found)
        if missing:
            print(f"[ERR] 未找到以下单元编号的 Markdown 讲义：{missing}", file=sys.stderr)
            return 1

    def report_res(res: dict[str, Any]) -> None:
        nonlocal exit_code
        print(format_result_line(res))
        for mc in (res.get("missing_chars") or [])[:5]:
            print(f"       {mc}")
        for loc in (res.get("overfull_locations") or [])[:3]:
            print(f"       {loc}")
        if args.strict and has_strict_issue(res):
            exit_code = 1

    if unit_jobs:
        workers = max(1, min(args.workers, len(unit_jobs)))
        if workers == 1 or len(unit_jobs) == 1:
            for u, p in unit_jobs:
                try:
                    res = build_single_unit(
                        cfg, u, p, pandoc_bin, xelatex_bin, tex_only=args.tex_only, include_toc=include_toc
                    )
                    report_res(res)
                except Exception as exc:
                    print(f"[FAIL] {config_loader.format_unit_label(cfg, u)}：{exc}", file=sys.stderr)
                    exit_code = 1
        else:
            results: dict[int, dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=workers) as ex:
                fut_map = {
                    ex.submit(
                        build_single_unit,
                        cfg,
                        u,
                        p,
                        pandoc_bin,
                        xelatex_bin,
                        tex_only=args.tex_only,
                        include_toc=include_toc,
                    ): u
                    for u, p in unit_jobs
                }
                for fut in as_completed(fut_map):
                    u = fut_map[fut]
                    try:
                        results[u] = fut.result()
                    except Exception as exc:
                        print(f"[FAIL] {config_loader.format_unit_label(cfg, u)}：{exc}", file=sys.stderr)
                        exit_code = 1
            for u in sorted(results):
                report_res(results[u])

    if args.summary:
        try:
            res = build_summary_pdf(cfg, pandoc_bin, xelatex_bin, tex_only=args.tex_only, include_toc=include_toc)
            report_res(res)
        except Exception as exc:
            print(f"[FAIL] 全书速查手册：{exc}", file=sys.stderr)
            exit_code = 1

    if args.book:
        try:
            res = build_book_pdf(cfg, pandoc_bin, xelatex_bin, tex_only=args.tex_only)
            report_res(res)
        except Exception as exc:
            print(f"[FAIL] 全书合订本：{exc}", file=sys.stderr)
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
