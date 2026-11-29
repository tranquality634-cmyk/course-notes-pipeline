# course-notes-pipeline

> **将高校纯板书/录屏课程端到端转化为「可彻底替代看课」的无损 Markdown 讲义与教材级 XeLaTeX PDF 合订本的自动化流水线。**

本仓库已在两门完整高校纯板书课程（《概率论与数理统计》固定机位 45 节录屏 → 20,973 行、56 图、17 份 PDF；《数学分析：Fourier 级数》移动机位 14 集录屏 → 4,277 行、15 张含公式语义图题板书图、7 份严格 PDF）中实战验证并持续沉淀，是**零硬编码通用复用模板**，深度适配 **Antigravity (`run_workflow`)** 并发多 Agent 编排。

---

## 一、核心架构与设计理念

```mermaid
flowchart LR
    V["videos/<br/>原始录屏"] --> P["engine/preprocess.py<br/>并发抽帧 + 片尾兜底 + mlx-whisper"]
    P --> F["frames/ + transcripts/<br/>板书原图 + 带时间戳逐字稿"]
    C["course.yaml<br/>唯一课程配置"] --> P
    C --> W["engine/run_unit.py<br/>阶段1: 双单元6并发3段式读图提取<br/>阶段2: 按序串行纯文本合订与跨单元归位"]
    R[".agent/rules/course-notes.md<br/>学科规则与错词表"] --> W
    F --> W
    W --> M["notes/第XX周.md + index.md<br/>唯一真源 Markdown"]
    M --> A["engine/audit_and_finalize.py<br/>零 Token 质检 + 跨单元扫描 + 速查汇总"]
    M --> B["engine/build_pdf.py<br/>Pandoc + filters.lua + template.tex + XeLaTeX"]
    C --> A
    C --> B
    B --> PDF["latex/*.tex + pdf/*.pdf<br/>单讲 PDF + 速查手册 + 全书合订本"]
```

- **单一真源（Single Source of Truth）**：所有内容修订只改 `notes/` 下的 Markdown，质检、速查汇总、`.tex` 与 `.pdf` 全部零 Token 本地脚本自动重建。
- **并发读图 + 串行合订**：阶段 1 每个子 Agent 独享上下文处理单视频并强制分 3 段写入防压缩；阶段 2 严禁读图、按序串行合订，零写冲突且自动完成正向/反向跨单元归位。
- **配置与引擎彻底解耦**：开一门新课**只需改 2 个文件（`course.yaml` 与 `.agent/rules/course-notes.md`）**，`engine/` 下全部脚本与 LaTeX 模板零修改复用。
- **新对话开箱即用**：内置 `prompts/` 4 段递进引导提示词，新开反重力对话直接复制粘贴，由 Agent 反过来一步步采访你完成初始化、试点校准、批量推进与出书。

---

## 二、授课介质预设矩阵（Presets）

| 预设目录 | 适用课程类型 | 状态 | 说明 |
| :--- | :--- | :---: | :--- |
| [`presets/A_blackboard_zh/`](./presets/A_blackboard_zh/) | **A 类：中文纯板书数理课** | ✅ **已跑通** | 固定机位 120s 与移动机位 60s 两门完整课程实战验证；含规则模板与两份真实课程配置范例 |
| [`presets/B_slides_lecture/`](./presets/B_slides_lecture/) | **B 类：PPT / 课件讲解课** | 🚧 预留 | 待实战确认翻页帧差去重与原版 PDF 课件融合方案 |
| [`presets/C_coding_lab/`](./presets/C_coding_lab/) | **C 类：代码实操 / IDE 录屏课** | 🚧 预留 | 待实战确认代码高保真转写与语法校验钩子 |
| [`presets/D_bilingual_en/`](./presets/D_bilingual_en/) | **D 类：全英文 / 中英双语课** | 🚧 预留 | 引擎已支持 `asr.language: en`，待补齐双语体例与术语对照规范 |

---

## 三、文件分工一览：哪些文件「每课必改」，哪些「完全不动」？

开一门新课时，只需关注表格前两行：

| 文件 / 目录 | 角色 | 开新课是否修改 | 说明 |
| :--- | :--- | :---: | :--- |
| **`course.yaml`** *(从 `course.example.yaml` 复制)* | 全课程唯一配置入口 | **必改** | 填课名、老师、视频命名正则、全书分篇、Whisper 学科术语表、正体算子表、手写体提醒、速查表标题 |
| **`.agent/rules/course-notes.md`** *(从对应预设模板复制)* | 学科写作红线与错词表 | **仅改第 5 节** | 第 0–4、6–7 节通用流程不动；只需填写第 5 节（学科正体算子、符号习惯、老师手写癖好、ASR 同音错词表） |
| `engine/config_loader.py` | 零依赖配置加载与通用解析 | **不用改** | 优先 PyYAML，缺失时自动用内置零依赖解析器，兼容 `run_workflow` 与 Python 3.9+ |
| `engine/preprocess.py` | 音频/并发抽帧/Whisper 转写 | **不用改** | 自动读取 `course.yaml` 的语言、模型、术语 Prompt、抽帧间隔与片尾兜底偏移 |
| `engine/run_unit.py` | 多单元并发提取+串行合订 | **不用改** | 自动读取 `course.yaml` 兼容按周/讲/章、单视频或 N 小节合一、持久化 `.meta.json` |
| `engine/audit_and_finalize.py` | 零 Token 质检与速查汇总 | **不用改** | 自动按配置校验尖括号图片（兼容含括号路径与含 `[a, b]` 语义图题）、正体算子、LaTeX 配对、表格列数、防压缩、跨单元锚点 |
| `engine/build_pdf.py` | Pandoc + XeLaTeX 编译器 | **不用改** | 自动注入课程元信息与分篇数组、清洗 Pandoc 3.x 含公式标题 PDF 书签，支持单讲/速查/合订本与 `--strict` 严格门禁 |
| `engine/latex/template.tex` | 教材级 XeLaTeX 模板 | **不用改** | 封面/页眉/题头/PDF 属性全变量注入；跨平台字体回退；印刷目录 `tocdepth=2` 与 PDF 书签 `bookmarksdepth=3` 独立控制 |
| `engine/latex/filters.lua` | Pandoc Lua 排版过滤器 | **不用改** | 4 色语义提示框、原位非浮动图框（图题原生渲染行内 LaTeX 公式）、宽表自动横置、超宽矩阵缩放 |
| `prompts/` | 反重力新对话引导提示词 | **直接复制** | 4 段端到端引导提示词，开新对话按顺序复制即可 |

> **自检速记（每开新课必调的 5 类核心信息）**：
> 1. 课程与出版元信息（课名、老师、学科标语、全书分篇 `book.parts`）；
> 2. 视频文件名正则与合并粒度（`video_unit_regex` / `video_section_regex` / `unit_filename_template`）；
> 3. Whisper 学科词表 `asr.initial_prompt`、语言 `asr.language` 与抽帧间隔 `frame_interval`；
> 4. 学科多字母正体表 `upright_tokens`（须在 `course.yaml` 与规则第 5.1 节保持一致）及文末速查表标题；
> 5. 第 1 讲试点后补充的**老师个人手写癖好**与**真实高频 ASR 错词表**。

---

## 四、开一门新课的标准 5 步 SOP（配合反重力新对话）

完整实操与故障排查详见 [`docs/new-course-sop.md`](./docs/new-course-sop.md)，日常开课只需走完以下 5 步：

### Step 0：准备新课目录与本地环境（一次性）

```bash
# 1. 克隆模板仓库作为新课程工作区
git clone <你的仓库地址> "新课程名称（教师名）"
cd "新课程名称（教师名）"

# 2. 创建虚拟环境并安装 Python 依赖
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# 3. 把课程录屏放入 videos/（可以先只放第 1 讲用于试点）
mkdir -p videos
```

本地命令行工具依赖（macOS 示例）：
```bash
brew install ffmpeg pandoc
# XeLaTeX：安装 MacTeX 或 TeX Live（需含 ctex / tcolorbox / adjustbox / pdflscape / needspace）
```

### Step 1：在 Antigravity 新对话中自动初始化配置

在反重力中打开这个新课程目录，开启一个**全新对话**，直接整段复制发送：
👉 **[`prompts/01_init_new_course.md`](./prompts/01_init_new_course.md)**

Agent 会自动扫描 `videos/` 命名规律，分步采访你确认课程信息、分篇、术语词表与正体算子，并自动生成 `course.yaml`、`.agent/rules/course-notes.md` 与预处理命令。

### Step 2：本地预处理（音频 + 抽帧 + 逐字稿）

按 Agent 给出的命令执行预处理（支持断点续跑、macOS 自动防休眠）：

```bash
# 推荐：先只预处理第 1 讲视频用于快速试点
.venv/bin/python engine/preprocess.py "videos/第1讲视频1.mp4" "videos/第1讲视频2.mp4"

# 或者一次性预处理 videos/ 下全部视频（若 HuggingFace 访问慢可加 HF_ENDPOINT 镜像）
HF_ENDPOINT=https://hf-mirror.com .venv/bin/python engine/preprocess.py

# 混合加速路线（无 Apple Silicon 或视频较多时推荐）：
# 本地仅做多进程音频提取与抽帧，再把 audio_batch/*.mp3 交给云端 GPU（如 Colab T4）跑 Whisper 写回 transcripts/*.txt
.venv/bin/python engine/preprocess.py --skip-whisper --frame-workers 6
```

### Step 3：第 1 讲试点提取与校准（最提质的一步！）

第 1 讲预处理完成后，直接复制发送：
👉 **[`prompts/02_pilot_and_calibrate.md`](./prompts/02_pilot_and_calibrate.md)**

Agent 只会先提取第 1 讲并输出「试点体检报告」（该老师独有的手写字母癖好、真实逐字稿错词 TOP 10、抽帧密度评估与单讲 PDF 样张），经你确认后自动回写配置与规则，再锁定标准推进全课。

### Step 4：批量双单元 6 并发推进

后续按批次复制发送（修改其中的 `[2, 3]` 为目标单元号）：
👉 **[`prompts/03_batch_run.md`](./prompts/03_batch_run.md)**

每批自动完成 6 并发读图提取、按序串行无损合订、自动双向跨单元归位、零 Token 质检与单讲 PDF 编译。

### Step 5：疑难清零与全书收官出书

全课跑完后，复制发送：
👉 **[`prompts/04_verify_and_publish.md`](./prompts/04_verify_and_publish.md)**

Agent 自动完成全量质检、120s 短片精确核实清零 `[待核实]`、跨单元收口、导出全书速查手册，并执行 `engine/build_pdf.py --all --summary --book --strict` 产出整套单讲 PDF、速查手册与全书合订本。

---

## 五、常用独立脚本命令速查

```bash
# 检查 course.yaml 解析结果
.venv/bin/python engine/config_loader.py

# 本地预处理（仅音频+抽帧，跳过语音转写）
.venv/bin/python engine/preprocess.py --skip-whisper --frame-workers 6

# 全量零 Token 质检 + 跨单元接缝报告 + 导出全书速查手册
.venv/bin/python engine/audit_and_finalize.py --audit --cross-unit-report --export-summary

# 编译单讲样张 / 仅生成 .tex / 全套一键编译（严格门禁）
.venv/bin/python engine/build_pdf.py --unit 1
.venv/bin/python engine/build_pdf.py --unit 1 --tex-only
.venv/bin/python engine/build_pdf.py --all --summary --book --strict
```
