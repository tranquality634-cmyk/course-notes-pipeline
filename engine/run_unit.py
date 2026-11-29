r"""
通用多单元并发课程讲义自动化工作流 (engine/run_unit.py)

完全由项目根目录 `course.yaml` 驱动，开新课无需修改本文件：
  - 兼容按“周 / 讲 / 章”组织，兼容“3 小节合一”“2 小节合一”或“单视频 = 单讲”。
  - 参数兼容 Args={"units": [1, 2]} / {"unit": 1} 以及向后兼容的 {"weeks": [1, 2]} / {"week": 1}。
  - Phase 1（跨单元并发视觉提取）：将目标单元缺失的小节一次性 parallel 并发提取
    （推荐每次 2 单元 = 最多 6 并发，各自独享上下文窗口，分 3 段读图并 3 段写入/追加）；
    元数据自动落盘 `notes/_parts/<name>.meta.json`，断点跳过时可完整复用元数据。
  - Phase 2（按编号升序串行纯文本合订）：使用 pipeline 按序依次启动纯文本合订子 Agent
    （严禁读图），杜绝 index.md 与跨单元文件写冲突，并支持正向/反向双向自动跨单元归位。
  - Phase 3（零 Token 自动质检与 LaTeX/PDF 自动编译）：逐单元调用 `engine/audit_and_finalize.py`
    与 `engine/build_pdf.py`。

调用方式（由主 Agent 通过 run_workflow 工具调用）：
  run_workflow(
      ScriptPath="<workspace>/engine/run_unit.py",
      Args={"units": [1, 2]},      # 可选：force_parts=False, skip_merge=False, build_pdf=True
      Description="双单元并发提取、顺次合订并质检第 01、02 讲义",
  )
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

WORKSPACE = Path(WORKSPACES[0])
ENGINE_DIR = WORKSPACE / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import config_loader  # noqa: E402

CFG = config_loader.load_config(WORKSPACE, args.get("config"))
COURSE = CFG["course"]
STRUCT = CFG["structure"]
DOMAIN = CFG["domain"]

TRANSCRIPTS_DIR = WORKSPACE / "transcripts"
FRAMES_DIR = WORKSPACE / "frames"
NOTES_DIR = WORKSPACE / "notes"
PARTS_DIR = NOTES_DIR / "_parts"

UNIT_LABEL = str(STRUCT.get("unit_label", "周"))
SUMMARY_HEADING = str(DOMAIN.get("summary_section_heading", "核心公式速查表"))
RULES_PATH = str(DOMAIN.get("rules_path", ".agent/rules/course-notes.md"))


def choose_python_bin() -> str:
    venv_py = WORKSPACE / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def parse_target_units(args_dict: dict) -> list[int]:
    for key in ("units", "weeks"):
        if key in args_dict and args_dict[key] is not None:
            raw_list = args_dict[key]
            if not isinstance(raw_list, list) or not raw_list:
                raise ValueError(f"Args['{key}'] 必须为非空列表，例如 Args={{'{key}': [1, 2]}}")
            return sorted({config_loader.parse_unit_arg(u, CFG) for u in raw_list})
    for key in ("unit", "week"):
        if key in args_dict and args_dict[key] is not None:
            return [config_loader.parse_unit_arg(args_dict[key], CFG)]
    raise ValueError("请在 Args 中传入 units（如 [1, 2]）或 unit（如 1）（亦兼容 weeks / week）")


def discover_unit_sections(unit_num: int) -> list[dict]:
    matched = []
    if not TRANSCRIPTS_DIR.is_dir():
        raise FileNotFoundError(f"逐字稿目录不存在：{TRANSCRIPTS_DIR}，请先运行 engine/preprocess.py。")
    for txt in sorted(TRANSCRIPTS_DIR.glob("*.txt")):
        stem = txt.stem
        extracted = config_loader.extract_unit_number_from_stem(CFG, stem)
        if extracted == unit_num:
            frames_dir = FRAMES_DIR / stem
            if not frames_dir.is_dir():
                raise FileNotFoundError(f"缺少对应板书抽帧目录：{frames_dir}")
            jpgs = sorted(p.name for p in frames_dir.glob("*.jpg"))
            if not jpgs:
                raise FileNotFoundError(f"板书抽帧目录为空：{frames_dir}")
            matched.append(
                {
                    "unit": unit_num,
                    "order": config_loader.extract_section_order_from_stem(CFG, stem),
                    "name": stem,
                    "transcript": txt,
                    "frames_dir": frames_dir,
                    "frames": jpgs,
                    "part_path": PARTS_DIR / f"{stem}.md",
                    "meta_path": PARTS_DIR / f"{stem}.meta.json",
                }
            )
    matched.sort(key=lambda x: (x["order"], x["name"]))
    if not matched:
        u_lbl = config_loader.format_unit_label(CFG, unit_num)
        raise FileNotFoundError(
            f"在 {TRANSCRIPTS_DIR} 中未找到 {u_lbl} 对应的逐字稿文件（当前正则：{STRUCT['video_unit_regex']}），"
            f"请先运行 engine/preprocess.py 或检查 course.yaml 中的 structure.video_unit_regex。"
        )
    return matched


PART_SCHEMA = {
    "type": "object",
    "properties": {
        "part_path": {"type": "string"},
        "line_count": {"type": "integer"},
        "starts_with_prev_unit": {"type": "string", "enum": ["none", "brief_review", "substantive"]},
        "prev_unit_topic": {"type": "string"},
        "continues_to_next_unit": {"type": "boolean"},
        "next_unit_topic": {"type": "string"},
        "board_notations": {"type": "array", "items": {"type": "string"}},
        "embedded_images": {"type": "array", "items": {"type": "string"}},
        "pending_verifications": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": [
        "part_path",
        "line_count",
        "starts_with_prev_unit",
        "prev_unit_topic",
        "continues_to_next_unit",
        "next_unit_topic",
        "board_notations",
        "embedded_images",
        "pending_verifications",
        "summary",
    ],
}

MERGE_SCHEMA = {
    "type": "object",
    "properties": {
        "unit_file": {"type": "string"},
        "line_count": {"type": "integer"},
        "embedded_images": {"type": "array", "items": {"type": "string"}},
        "pending_verifications": {"type": "array", "items": {"type": "string"}},
        "cross_unit_status": {"type": "string"},
        "updated_other_units": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": [
        "unit_file",
        "line_count",
        "embedded_images",
        "pending_verifications",
        "cross_unit_status",
        "updated_other_units",
        "summary",
    ],
}


def format_upright_hint() -> str:
    fn_toks = [f"`\\mathrm{{{t}}}(\\cdot)`" for t in DOMAIN.get("upright_tokens") or []]
    st_toks = [f"`\\mathrm{{{t}}}`" for t in DOMAIN.get("standalone_upright_tokens") or []]
    parts = fn_toks + st_toks + ["`\\mathrm{d}x`"]
    return "、".join(parts)


def format_handwriting_block() -> str:
    notes = [str(x).strip() for x in (DOMAIN.get("handwriting_notes") or []) if str(x).strip()]
    if not notes:
        return "   - 严格核对板书符号与逐字稿语音，避免混淆易相像手写字母。"
    return "\n".join(f"   - {n}" for n in notes)


def build_part_prompt(sec: dict, idx: int, total: int, unit_num: int) -> str:
    frames = sec["frames"]
    n = len(frames)
    c1 = max(1, n // 3)
    c2 = max(c1 + 1, (2 * n) // 3)
    seg1 = frames[: c1 + 1]
    seg2 = frames[c1 : c2 + 1]
    seg3 = frames[c2:]

    u_lbl = config_loader.format_unit_label(CFG, unit_num)
    course_title = COURSE["title"]
    instructor = COURSE["instructor"]
    sec_desc = f"{u_lbl}完整单视频" if total == 1 else f"{u_lbl}第 {idx}/{total} 小节"

    if total == 1:
        boundary = (
            f"本视频即本{UNIT_LABEL}完整单视频。请同时注意开头与结尾：\n"
            f"- 若开头是 1～2 分钟简短口头复习，标 starts_with_prev_unit='brief_review'；"
            f"若是上一{UNIT_LABEL}未完的实质推导/重要补充，请在草稿最开头独立作为一个顶层 `## ` 节，"
            f"标 starts_with_prev_unit='substantive' 并写明 prev_unit_topic。\n"
            f"- 重点检查片尾兜底帧，确保下课前最后写下的定义、定理或条件不遗漏；"
            f"若结尾留待下一{UNIT_LABEL}续讲，标 continues_to_next_unit=true 并写明 next_unit_topic。"
        )
    elif idx == 1:
        boundary = (
            f"本小节是本{UNIT_LABEL}第 1 小节。请仔细判断开头部分是否属于上一{UNIT_LABEL}遗留内容："
            f"若是 1～2 分钟简短口头复习，在 JSON 中标 starts_with_prev_unit='brief_review'；"
            f"若是上一{UNIT_LABEL}未完的实质推导或重要补充，请在草稿最开头独立作为一个顶层 `## ` 节，"
            f"并在 JSON 中标 starts_with_prev_unit='substantive' 且写明 prev_unit_topic。"
            f"结尾若因下课打断，如实完整保留已讲步骤，不脑补下节。"
        )
    elif idx == total:
        boundary = (
            f"本小节是本{UNIT_LABEL}最后 1 小节。请重点检查片尾兜底帧，确保下课前最后写下的定义、"
            f"记号或条件不遗漏；若结尾留待下一{UNIT_LABEL}续讲，完整保留全部内容并在 JSON 中标 continues_to_next_unit=true。"
        )
    else:
        boundary = (
            f"本小节是本{UNIT_LABEL}第 {idx} 小节，承上启下。如实完整还原开头续推与结尾已讲步骤，不脑补前后小节，拼接由阶段 2 完成。"
        )

    return f"""你是《{course_title}》（{instructor}）课程讲义整理专家。
请严格遵循项目规则 `{RULES_PATH}`，独立完成 {sec_desc} 的无损完整讲义提取，写入：
`{sec["part_path"]}`

### 严格输入范围（严禁越界读取其他小节图片或 videos/ 原视频）
- 逐字稿：`{sec["transcript"]}`
- 板书帧目录：`{sec["frames_dir"]}`（共 {n} 帧，含片尾兜底帧）

### 必须分 3 段读图并分 3 段写入/追加（防输出压缩）
1. **第 1 段**：读取逐字稿前 1/3 与板书帧 {seg1}，用 `write_file(Overwrite=True)` 写入第 1 段至 `{sec["part_path"]}`。
2. **第 2 段**：读取逐字稿中 1/3 与板书帧 {seg2}，用 `write_file(Append=True)` 追加第 2 段至 `{sec["part_path"]}`。
3. **第 3 段**：读取逐字稿后 1/3 至末尾与板书帧 {seg3}，用 `write_file(Append=True)` 追加第 3 段至 `{sec["part_path"]}`。
（在合理知识点边界切分，不要在单个推导公式中途截断。）

### 核心硬性红线
1. **彻底替代看课的无损讲义**：非摘要非总结，保留所有过渡思路、动机解释、反例、极端值交叉验证、课堂例题、物理/历史案例与口头提醒。
2. **第一视角教材行文，禁止会议纪要风与跳步**：严禁“老师在本段介绍了……”“化简可得”“同理可证”“略去计算”；黑板每步代数变形、拆项、换元、放缩、极限论证必须用 `$$...$$`（配合 `\\begin{{aligned}}...\\end{{aligned}}`）完整展开。
3. **LaTeX 正体统一与板书忠实度**：
{format_handwriting_block()}
   - **所有多字母数学算子、函数名及缩写一律使用 `\\mathrm{{...}}`**（如 {format_upright_hint()}），严禁正斜体混用。
   - 表格单元格内的条件概率/竖线请用 `\\mid` 或 `\\lvert \\rvert`，严禁裸写 `|` 导致 Markdown 表格断列。
   - 正文推导、记号与数值忠实于板书；若课堂口述省略了极端边界条件，不得篡改原推导主线，而在对应位置用简短括号或 `> **严谨性补注**：` 块补充。
4. **Markdown 图片防破图与语义图题规范**：板书出现几何示意图、函数曲线、坐标区域或结构关系图时，挑选最清晰无遮挡帧（移动机位遇远景糊帧须顺延 1–2 帧切回特写，严禁嵌入糊帧），**必须用尖括号包裹路径**并附简明语义图题（支持行内 LaTeX 公式）：
   `![简明语义图题（如：函数 $f(x)$ 的周期延拓示意图）](<../../frames/{sec["name"]}/MMmSSs.jpg>)`
5. **口头补充原位穿插 & 零时间标注**：口头直觉、历史/物理案例、易错提醒用引用块 `>` 穿插在对应推导旁；正文与标题严禁残留 `[MM:SS]` 时间戳；不写顶部目录或结尾速查表。
6. **盲区/遮挡零编造红线**：结合前后帧及逐字稿仍无法 100% 确定时，严禁编造，原位标注 `[待核实 @MM:SS：疑似……，原因：……]` 并列入返回 JSON。

### 本小节衔接说明
{boundary}

完成后核对 `{sec["part_path"]}` 行数与格式，调用 `finish` 返回符合 schema 的 JSON。
"""


def build_merge_prompt(unit_num: int, sections: list[dict], part_reports: list[dict]) -> str:
    u_lbl = config_loader.format_unit_label(CFG, unit_num)
    unit_file = NOTES_DIR / config_loader.format_unit_filename(CFG, unit_num)
    prev_u, next_u = config_loader.adjacent_units(CFG, WORKSPACE, unit_num)
    prev_file = (NOTES_DIR / config_loader.format_unit_filename(CFG, prev_u)) if prev_u is not None else None
    next_file = (NOTES_DIR / config_loader.format_unit_filename(CFG, next_u)) if next_u is not None else None
    prev_exists = prev_file is not None and prev_file.is_file()
    next_exists = next_file is not None and next_file.is_file()
    part_paths = "\n".join(f"- `{s['part_path']}`" for s in sections)

    return f"""你是《{COURSE['title']}》课程讲义的阶段 2 纯文本合订编辑。
**严禁读取 `frames/` 下的任何图片或 `videos/` 原视频！** 你只能纯文本读取以下文件和 `notes/index.md`：
{part_paths}

目标输出文件：`{unit_file}`
索引文件：`{NOTES_DIR / 'index.md'}`

### 阶段 1 提取摘要（供定位跨{UNIT_LABEL}衔接与符号统一）
{json.dumps(part_reports, ensure_ascii=False, indent=2)}

### 跨{UNIT_LABEL}文件现存状态（合订前实时检测）
- 上一{UNIT_LABEL}文件：{prev_file if prev_file else '无'}（当前存在={prev_exists}）
- 下一{UNIT_LABEL}文件：{next_file if next_file else '无'}（当前存在={next_exists}）

### 必须严格执行的合订规范（参照 `{RULES_PATH}`）
1. **无损完整合订（防输出截断）**：严禁压缩、删减任何公式推导或引用块！建议分 3 次有序写入/追加 `write_file`（Overwrite -> Append -> Append）将全部内容无损写入 `{unit_file}`。
2. **无缝拼接课间断点**：彻底消除各小节之间被下课打断的同一知识点断层（删除“下节继续/接上节/时间到了/先休息”痕迹），使整份讲义一气呵成。
3. **跨{UNIT_LABEL}锚点标准化（机器可读）**：
   - 若开头仅是 1～2 分钟口头简要复习 → 直接精简去除；
   - 若开头是上一{UNIT_LABEL}未完的实质残段推导/重要补充（`starts_with_prev_unit='substantive'`）：
     * 若上一{UNIT_LABEL}文件存在（{prev_exists}）：将其无损剪切并无缝合入 `{prev_file}` 的 `<!-- CONTINUES_NEXT -->` 处并移除该标记，同步更新 `{prev_file}` 速查表与 `notes/index.md`；
     * 若上一{UNIT_LABEL}文件不存在：必须作为 `{unit_file}` 的**第一个二级标题**独立置顶，格式严格固定为：
       ```markdown
       ## [待归位：接上一大课未完] <小节标题>
       <!-- BELONGS_TO_PREV -->

       （完整无损内容）

       ---
       ```
       （`<!-- BELONGS_TO_PREV -->` 独占一行，块末必须有单独一行 `---` 分隔本{UNIT_LABEL}主体章节。）
   - **区分“自然跨{UNIT_LABEL}大节续讲”**：若上一{UNIT_LABEL}文件存在且末尾有 `<!-- CONTINUES_NEXT -->`，但本{UNIT_LABEL}是整大节自然承接而非短残段回切，请把 `{prev_file}` 的 `<!-- CONTINUES_NEXT -->` 替换为 `<!-- CONTINUED_IN_NEXT_UNIT -->`，避免质检误报悬空。
   - **反向自动归位**：若下一{UNIT_LABEL}文件存在（{next_exists}），读取其顶部检查是否存在 `<!-- BELONGS_TO_PREV -->` 块；若存在，将其无损剪切并无缝合入 `{unit_file}` 对应知识点末尾，同步清理两处衔接标记并更新 `notes/index.md`。
   - 若本{UNIT_LABEL}末尾未讲完留待下一{UNIT_LABEL}残段续补（且下一{UNIT_LABEL}尚未归位）：在未讲完小节正文末尾**独占一行**写入 `<!-- CONTINUES_NEXT -->`（置于 `---` 与 `## {SUMMARY_HEADING}` 之前）。
4. **图片路径防破图与语义图题保留**：将所有 `![...](<../../frames/...>)` 或未加尖括号的 `![...](../../frames/...)` 统一修正为带尖括号的相对路径并保留（或补写）准确的简明语义图题（防止跨节合订时默认文件名图注与实际知识点错位）：
   `![简明语义图题](<../frames/<原课次名>/MMmSSs.jpg>)`
5. **排版、正体与零冗余**：
   - 标题 `# {u_lbl}：<核心主题>` 后直接进入正文，不写冗长顶部目录/总览；
   - 统一全篇章节编号、数学符号与多字母正体 `\\mathrm{{...}}`（如 {format_upright_hint()}）；
   - 核查 `$$` 与 `\\begin{{...}}/\\end{{...}}` 配对、Markdown 表格中无裸 `|` 断列；
   - 正文与标题不保留任何 `[MM:SS]` 时间标注（仅允许 `[待核实 @MM:SS：...]`）；
   - 文末统一保留两个机器可读二级标题：`## {SUMMARY_HEADING}`（紧凑横向对比表）与 `## 待核实清单`（无则写一行“无”）。
6. **更新极简 `notes/index.md`**：只保留 1 张 4 列表格（`{UNIT_LABEL}次 | 核心主题 | 讲义链接 | 跨{UNIT_LABEL}衔接状态`），按编号升序排列，**严禁在表格下方展开任何清单或说明**。

完成后调用 `finish` 返回符合 schema 的 JSON。
"""


# ---- Workflow 主流程 ----
target_units = parse_target_units(args)
force_parts = bool(args.get("force_parts", False))
skip_merge = bool(args.get("skip_merge", False))

PARTS_DIR.mkdir(parents=True, exist_ok=True)
unit_sections: dict[int, list[dict]] = {}
for u in target_units:
    unit_sections[u] = discover_unit_sections(u)

unit_labels = "、".join(config_loader.format_unit_label(CFG, u) for u in target_units)
total_secs = sum(len(v) for v in unit_sections.values())
log(f"目标课程：《{COURSE['title']}》 | 批次：{unit_labels}（共 {len(target_units)} {UNIT_LABEL}、{total_secs} 个视频片段）")

# ---- Phase 1：所有目标单元的缺失小节一次性并发提取 ----
phase(f"阶段 1：{unit_labels} 并发提取（自动断点跳过已有 _parts）")
to_run = []
reports_by_unit: dict[int, list[dict]] = {u: [] for u in target_units}

for u in target_units:
    secs = unit_sections[u]
    u_lbl = config_loader.format_unit_label(CFG, u)
    for idx, sec in enumerate(secs, start=1):
        p = sec["part_path"]
        mp = sec["meta_path"]
        if not force_parts and p.is_file() and p.stat().st_size > 2000:
            lc = len(p.read_text(encoding="utf-8").splitlines())
            if mp.is_file():
                cached_rep = json.loads(mp.read_text(encoding="utf-8"))
                cached_rep["cached"] = True
                cached_rep["line_count"] = lc
            else:
                cached_rep = {
                    "part_path": str(p),
                    "line_count": lc,
                    "cached": True,
                    "summary": "已复用先前生成的草稿，请以文件内容为准。",
                }
            log(f"[{u_lbl}·片段 {idx}] 已存在有效草稿，自动跳过：{p.name} ({lc} 行)")
            reports_by_unit[u].append(cached_rep)
        else:
            to_run.append((u, idx, len(secs), sec))

if to_run:
    log(f"并行启动 {len(to_run)} 个独立子 Agent 提取缺失片段...")
    new_reports = await parallel(
        to_run,
        lambda item: agent(
            build_part_prompt(item[3], item[1], item[2], item[0]),
            schema=PART_SCHEMA,
            role=f"提取{config_loader.format_unit_label(CFG, item[0])}片段{item[1]}",
            type_name="self",
            workspace="inherit",
            model="inherit",
        ),
    )
    for (u, idx, _, sec), rep in zip(to_run, new_reports):
        sec["meta_path"].write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        reports_by_unit[u].append(rep)
        u_lbl = config_loader.format_unit_label(CFG, u)
        log(
            f"[{u_lbl}·片段 {idx}] 提取完成 -> {Path(rep['part_path']).name} ({rep['line_count']} 行) | "
            f"prev={rep['starts_with_prev_unit']} | next={rep['continues_to_next_unit']} | "
            f"imgs={len(rep['embedded_images'])} | pending={len(rep['pending_verifications'])}"
        )

# ---- Phase 2：按单元编号升序串行纯文本合订（零并发写冲突，自动实时跨单元归位）----
merge_results: dict[int, dict] = {}
if not skip_merge:
    phase(f"阶段 2：{unit_labels} 按序独立纯文本无缝合订")

    async def merge_one_unit(u: int) -> dict:
        u_lbl = config_loader.format_unit_label(CFG, u)
        res = await agent(
            build_merge_prompt(u, unit_sections[u], reports_by_unit[u]),
            schema=MERGE_SCHEMA,
            role=f"合订{u_lbl}讲义",
            type_name="self",
            workspace="inherit",
            model="inherit",
        )
        log(
            f"[{u_lbl}合订完成] -> {res['unit_file']} ({res['line_count']} 行) | "
            f"imgs={len(res['embedded_images'])} | "
            f"pending={len(res['pending_verifications'])} | "
            f"状态={res['cross_unit_status']}"
        )
        return res

    ordered_merges = await pipeline(target_units, merge_one_unit)
    for u, res in zip(target_units, ordered_merges):
        merge_results[u] = res

    # ---- Phase 3：零 Token 自动质检与 LaTeX/PDF 自动编译 ----
    phase(f"阶段 3：{unit_labels} 零 Token 自动质检与 LaTeX/PDF 编译")
    build_pdf_flag = bool(args.get("build_pdf", True))
    py_bin = choose_python_bin()
    cfg_flags = ["--config", str(args["config"])] if args.get("config") else []

    for u in target_units:
        u_lbl = config_loader.format_unit_label(CFG, u)
        u_num = config_loader.format_unit_number(CFG, u)
        audit_cmd = [
            py_bin,
            str(ENGINE_DIR / "audit_and_finalize.py"),
            "--audit",
            "--unit",
            u_num,
            *cfg_flags,
        ]
        proc = subprocess.run(audit_cmd, capture_output=True, text=True)
        for line in (proc.stdout or "").splitlines():
            log(line)
        if proc.returncode != 0:
            log(f"[{u_lbl}质检告警] audit_and_finalize.py 返回退出码 {proc.returncode}，请检查上述 ERROR。")
            if proc.stderr:
                log(proc.stderr.strip())

        build_script = ENGINE_DIR / "build_pdf.py"
        if build_pdf_flag and build_script.is_file():
            pdf_cmd = [py_bin, str(build_script), "--unit", str(u), *cfg_flags]
            pdf_proc = subprocess.run(pdf_cmd, capture_output=True, text=True)
            if pdf_proc.returncode == 0:
                for line in (pdf_proc.stdout or "").splitlines():
                    log(line)
            else:
                tex_proc = subprocess.run(pdf_cmd + ["--tex-only"], capture_output=True, text=True)
                for line in (tex_proc.stdout or "").splitlines():
                    log(line)
                log(
                    f"[{u_lbl}提示] 已生成对应 .tex；若当前环境无权访问 TeX Live，请手动执行："
                    f".venv/bin/python engine/build_pdf.py --unit {u_num}"
                )

print(
    {
        "course": COURSE["title"],
        "units": target_units,
        "parts_run": len(to_run),
        "parts_cached": total_secs - len(to_run),
        "merges": merge_results,
    }
)
