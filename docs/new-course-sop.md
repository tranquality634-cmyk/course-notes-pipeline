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
- [ ] 在 Antigravity 打开新对话并发送 `prompts/01_init_new_course.md`。
- [ ] 已核对 `course.yaml` 的 5 类必改配置：
  - [ ] `course.title` / `instructor` / `category` / `subtitle`
  - [ ] `structure.unit_label` / `unit_filename_template` / `unit_file_regex` / `video_unit_regex` / `video_section_regex`
  - [ ] `asr.language` / `frame_interval` / `initial_prompt`（30–50 个本课术语）
  - [ ] `domain.upright_tokens` / `standalone_upright_tokens` / `summary_section_heading` / `summary_filename`
  - [ ] `book.output_basename` / `parts`（若课程不分篇设为 `[]`）
- [ ] 已核对 `.agent/rules/course-notes.md` 第 5 节的符号规范与初始错词表。
- [ ] 运行 `.venv/bin/python engine/config_loader.py` 无报错，且所有视频文件名都能正确命中单元编号。

### 阶段 1：预处理与第 1 讲试点校准（配合 `prompts/02_pilot_and_calibrate.md`）
- [ ] 对第 1 讲运行 `engine/preprocess.py`，抽查 2–3 张 `frames/` 图片是否清晰可读、片尾倒数 30s/15s/5s 帧是否存在。
- [ ] 发送 `prompts/02_pilot_and_calibrate.md`，先只跑第 1 个单元。
- [ ] 人工花 5 分钟快速通读第 1 讲成品 Markdown 和单讲 PDF，重点确认：
  - [ ] 有无该老师特有手写体被认错 → 补充进 `course.yaml` 的 `domain.handwriting_notes` 与规则 §5.1；
  - [ ] 有无专业术语/人名被 Whisper 持续听错 → 补充进 `asr.initial_prompt` 与规则 §5.3；
  - [ ] 120s 抽帧是否够密 → 若擦黑板极快，改小 `asr.frame_interval`（如 `60` 或 `90`）；
  - [ ] 单讲 PDF 是否 0 缺字、0 严重溢出。

### 阶段 2：全课预处理与批量推进（配合 `prompts/03_batch_run.md`）
- [ ] 对剩余全部视频运行 `.venv/bin/python engine/preprocess.py`（可挂机运行，macOS 自动防休眠且支持中断续跑）。
- [ ] 按每次 2 个单元（总并发片段数 ≤ 6）依次发送 `prompts/03_batch_run.md`。
- [ ] 每批结束后确认全量 `engine/audit_and_finalize.py --audit` 为 `错误 0`。

### 阶段 3：疑难清零与成书编译（配合 `prompts/04_verify_and_publish.md`）
- [ ] 发送 `prompts/04_verify_and_publish.md`。
- [ ] 所有 `[待核实 @MM:SS：...]` 通过 120s 短片精确核实清零。
- [ ] 所有自然跨单元续讲的 `<!-- CONTINUES_NEXT -->` 收口为 `<!-- CONTINUED_IN_NEXT_UNIT -->`，跨单元报告 0 悬空。
- [ ] 全书速查手册导出成功，且 `engine/build_pdf.py --all --summary --book --strict` 退出码 `0`。

---

## 三、常见故障排查

| 现象 | 原因 | 解决方法 |
| :--- | :--- | :--- |
| `engine/run_unit.py` 报错 `未找到第XX周对应的逐字稿` | `course.yaml` 的 `video_unit_regex` 与实际文件名格式不匹配 | 检查 `videos/` 文件名实际格式（如是 `L01`、`第1讲` 还是 `01_`），调整 `video_unit_regex` 后运行 `config_loader.py` 验证 |
| `audit_and_finalize.py` 报 Markdown 表格列数不一致 | 表格单元格里的条件概率 `P(A|B)` 或绝对值 `|x|` 裸写了管道符 `|` | 改为 `P(A \mid B)` 与 `\lvert x \rvert` |
| `build_pdf.py` 报 `Missing character`（缺字） | 讲义中出现了中文字体未覆盖的特殊 Unicode 字符（如带重音拉丁字母、冷门符号） | 在 `engine/latex/template.tex` 的 `\newunicodechar` 区添加对应 LaTeX 映射，或改用标准数学命令 |
| `build_pdf.py` 在 `run_workflow` 沙箱中仅生成了 `.tex` | 沙箱无权访问用户家目录下的 TeX Live 二进制 | 属于正常降级保护；在本地终端运行提示的 `.venv/bin/python engine/build_pdf.py --unit XX` 即可 |
| HuggingFace 下载 `mlx-whisper` 模型超时 | 网络访问受限 | 命令前加 `HF_ENDPOINT=https://hf-mirror.com` |
| 某小节合订中途意外中断 | 网络波动或上下文超时 | 直接重发同一句提示词；已完成的 `notes/_parts/*.md` 与 `.meta.json` 会自动断点跳过，无需重跑 |
