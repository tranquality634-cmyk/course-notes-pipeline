# 开一门新课的完整实操 SOP 与故障排查

本文档是对根目录 `README.md` 的细化操作手册，适合每次新开一门课程时逐项对照执行。

---

## 一、环境准备清单（仅首次在新机器上执行）

1. **Python 3.11+（引擎脚本最低兼容 Python 3.9+）**
   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install --upgrade pip
   .venv/bin/python -m pip install -r requirements.txt
   ```
   > 若在非 Apple Silicon 设备（如 Linux/Windows/Intel Mac）上运行，可把 `requirements.txt` 中的 `mlx-whisper` 替换为 `faster-whisper` 并微调 `engine/preprocess.py` 中的 `transcribe_audio()`。
2. **FFmpeg / FFprobe**（音频提取、并发抽帧、120s 短片核实）
   ```bash
   brew install ffmpeg        # macOS
   # sudo apt install ffmpeg  # Ubuntu / Debian
   ```
3. **Pandoc 3.x**（Markdown + Lua Filter → XeLaTeX）
   ```bash
   brew install pandoc        # macOS
   ```
4. **TeX Live / MacTeX（XeLaTeX）**
   - 需包含中文宏包 `ctex` 与排版宏包：`tcolorbox`、`tikz`、`adjustbox`、`booktabs`、`longtable`、`pdflscape`、`needspace`、`fancyhdr`、`fancyvrb`、`hyperref`、`bookmark`、`lastpage`、`newunicodechar`、`cancel`、`bm`、`ulem`、`enumitem`、`microtype`。
   - 验证命令：
     ```bash
     pandoc --version | head -n 1
     xelatex --version | head -n 1
     ```

---

## 二、新课 5 步执行检查单（Checklist）

### 阶段 0：初始化（配合 `prompts/01_init_new_course.md`）
- [ ] 已从本模板仓库新建/克隆独立课程目录，并放好至少第 1 讲的视频至 `videos/`。
  > **多 P 课程视频扁平命名技巧**：若使用 `BBDown` 下载 B 站分 P 合集，推荐直接加 `-M "<pageTitle>"`（例如 `BBDown <BV号> -p 47-60 --work-dir videos -M "<pageTitle>"`），让所有分 P 以扁平文件名直接落在 `videos/` 根目录，便于 `video_unit_regex` / `video_section_regex` 直接匹配。
- [ ] 在 Antigravity 打开新对话并发送 `prompts/01_init_new_course.md`。
- [ ] 已核对 `course.yaml` 的 5 类必改配置：
  - [ ] `course.title` / `instructor` / `category` / `subtitle`
  - [ ] `structure.unit_label` / `unit_filename_template` / `unit_file_regex` / `video_unit_regex` / `video_section_regex`
  - [ ] `asr.language` / `frame_interval`（固定机位 `120`；移动机位或偶发切远景推荐 `60`） / `initial_prompt`（30–50 个本课术语）
  - [ ] `domain.upright_tokens` / `standalone_upright_tokens` / `summary_section_heading` / `summary_filename`
  - [ ] `book.output_basename` / `parts`（若课程不分篇设为 `[]`）
- [ ] 已核对 `.agent/rules/course-notes.md` 第 5 节的符号规范与初始错词表。
- [ ] 运行 `.venv/bin/python engine/config_loader.py` 无报错，且所有视频文件名都能正确命中单元编号。

### 阶段 1：预处理与第 1 讲试点校准（配合 `prompts/02_pilot_and_calibrate.md`）
- [ ] 对第 1 讲运行 `engine/preprocess.py`（或采用**本地 + 云端 GPU 混合预处理路线**：本地跑 `.venv/bin/python engine/preprocess.py --skip-whisper --frame-workers 6` 产出 `audio_batch/*.mp3` 与 `frames/`，再将 MP3 交由 Colab T4 等云端 GPU 运行 `openai-whisper` (`large-v3-turbo`)，按每行 `[MM:SS] 文本` 格式写回 `transcripts/<原课次名>.txt`），抽查 2–3 张 `frames/` 图片是否清晰可读、片尾倒数 30s/15s/5s 帧是否存在。
- [ ] 发送 `prompts/02_pilot_and_calibrate.md`，先只跑第 1 个单元。
- [ ] 人工花 5 分钟快速通读第 1 讲成品 Markdown 和单讲 PDF，重点确认：
  - [ ] 有无该老师特有手写体被认错 → 补充进 `course.yaml` 的 `domain.handwriting_notes` 与规则 §5.1；
  - [ ] 有无专业术语/人名被 Whisper 持续听错 → 补充进 `asr.initial_prompt` 与规则 §5.3；
  - [ ] 抽帧密度与机位是否匹配 → 若为移动机位/偶发切远景或擦黑板极快，改小 `asr.frame_interval`（如 `60`）并在 `handwriting_notes` 注明遇糊帧顺延 1–2 帧拼全、严禁嵌糊帧；
  - [ ] 板书嵌图是否已附准确语义图题 `![语义图题](<...>)`（支持行内 LaTeX 公式）；
  - [ ] 单讲 PDF 是否 0 缺字、0 严重溢出、PDF 书签含公式标题无 `\pi` 等源码泄漏。

### 阶段 2：全课预处理与批量推进（配合 `prompts/03_batch_run.md`）
- [ ] 对剩余全部视频运行 `.venv/bin/python engine/preprocess.py`（可挂机运行，macOS 自动防休眠且支持中断续跑）。
- [ ] 按每次 2 个单元（总并发片段数 ≤ 6）依次发送 `prompts/03_batch_run.md`。
- [ ] 每批结束后确认全量 `engine/audit_and_finalize.py --audit` 为 `错误 0`。

### 阶段 3：疑难清零、可选跨模型审校与成书编译（配合 `prompts/04_verify_and_publish.md`）
- [ ] 发送 `prompts/04_verify_and_publish.md`。
- [ ] 所有 `[待核实 @MM:SS：...]` 通过 120s 短片精确核实清零。
- [ ] 所有自然跨单元续讲的 `<!-- CONTINUES_NEXT -->` 收口为 `<!-- CONTINUED_IN_NEXT_UNIT -->`，跨单元报告 0 悬空。
- [ ] **（推荐可选）跨模型逐行审校 + 教学目的对照核查**：
  - 将全书或单讲 Markdown 交由另一模型做数学严谨性与排版体检，分级为 P0（硬性错误）/ P1（条件边界遗漏）/ P2（纯措辞与个人符号偏好）；
  - **改动 P0/P1 前必须先回查原课逐字稿**：区分“老师有意安排的教学节奏/启发式铺垫”与“笔记整理笔误”——属于教学设计者保留原推导主线并用 `> **严谨性补注**：` 补齐边界条件，不以纯书斋严谨性抹杀课堂启发感；
  - **四层联动核对**：凡修订定理或公式条件，务必同步检查正文推导、单节文末速查表、全局速查手册（重跑 `--export-summary`）与最终 PDF 成品完全一致。
- [ ] 全书速查手册导出成功，且 `engine/build_pdf.py --all --summary --book --strict` 退出码 `0`。

---

## 三、常见故障排查

| 现象 | 原因 | 解决方法 |
| :--- | :--- | :--- |
| `engine/run_unit.py` 报错 `未找到第XX周对应的逐字稿` | `course.yaml` 的 `video_unit_regex` 与实际文件名格式不匹配 | 检查 `videos/` 文件名实际格式（如是 `L01`、`第1讲` 还是 `01_`），调整 `video_unit_regex` 后运行 `config_loader.py` 验证 |
| `audit_and_finalize.py` 报 Markdown 表格列数不一致 | 表格单元格里的条件概率 `P(A|B)` 或绝对值 `|x|` 裸写了管道符 `|` | 改为 `P(A \mid B)` 与 `\lvert x \rvert` |
| 视频/帧路径含半角括号如 `...(2)/05m00s.jpg` 或图题含区间 `[a, b]` | 普通 Markdown 链接遇 `)` 会提前截断 | 路径必须用尖括号 `<...>` 包裹，如 `![区间 $[a,b]$ 示意图](<../frames/...(2)/05m00s.jpg>)`（引擎正则已兼容含括号路径与单层嵌套方括号图题） |
| Pandoc 3.x 生成 PDF 书签出现 `\pi` / `\mathbb{Z}` 等原始命令，或图题内公式变成 `\textbackslash{}` | Pandoc 对含数学标题的 `\texorpdfstring` 保留原始命令，且旧版过滤器对图题做了纯文本转义 | 已在 `engine/build_pdf.py`（`clean_tex_bookmarks`）、`engine/latex/template.tex`（`bookmarksdepth=3` + 完整符号映射）与 `engine/latex/filters.lua`（AST 保留渲染图题）中内置修复，直接重建即可 |
| 云端 GPU 跑 `faster-whisper` 遇 CUDA 13 缺 `libcublas.so.12` 或 PyAV 报错 | Colab 新镜像已升级 CUDA 13 / PyTorch 新版 | 改用原生 PyTorch 的 `openai-whisper`（`large-v3-turbo`）直接推理并按 `[MM:SS] 文本` 写出 `transcripts/<stem>.txt`，零额外依赖冲突 |
| `build_pdf.py` 报 `Missing character`（缺字） | 讲义中出现了中文字体未覆盖的特殊 Unicode 字符（如带重音拉丁字母、冷门符号） | 在 `engine/latex/template.tex` 的 `\newunicodechar` 区添加对应 LaTeX 映射，或改用标准数学命令 |
| `build_pdf.py` 在 `run_workflow` 沙箱中仅生成了 `.tex` | 沙箱无权访问用户家目录下的 TeX Live 二进制 | 属于正常降级保护；在本地终端运行提示的 `.venv/bin/python engine/build_pdf.py --unit XX` 即可 |
| HuggingFace 下载 `mlx-whisper` 模型超时 | 网络访问受限 | 命令前加 `HF_ENDPOINT=https://hf-mirror.com` |
| 某小节合订中途意外中断 | 网络波动或上下文超时 | 直接重发同一句提示词；已完成的 `notes/_parts/*.md` 与 `.meta.json` 会自动断点跳过，无需重跑 |
