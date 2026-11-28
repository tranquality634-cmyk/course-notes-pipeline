# 反重力（Antigravity）新对话开箱引导提示词包

每开一门新课程项目时，你**不需要背诵命令或手动改一堆配置文件**。只需将新课程视频放入 `videos/`，在反重力中打开新对话，按顺序复制以下 4 段提示词之一发送，Agent 会反过来一步步引导你确认信息、自动落盘配置并推进全流程：

| 阶段 | 提示词文件 | 使用时机 | Agent 会自动帮你完成什么 |
| :--- | :--- | :--- | :--- |
| **阶段 0** | [01_init_new_course.md](./01_init_new_course.md) | 刚克隆模板并放入视频，打开**第 1 个新对话** | 自动扫描 `videos/` 推导命名规律 → 分步采访确认课程/分篇/介质 → 自动生成 `course.yaml` 与 `.agent/rules/course-notes.md` → 校验环境并给出预处理命令 |
| **阶段 1** | [02_pilot_and_calibrate.md](./02_pilot_and_calibrate.md) | 第 1 讲（或全课）`preprocess.py` 跑完后 | 只先提取第 1 讲试点 → 自动做「手写体癖好 / 高频错词 / 抽帧密度 / 样张 PDF」体检 → 经你确认后自动回写配置与规则 |
| **阶段 2** | [03_batch_run.md](./03_batch_run.md) | 校准定稿后，批量推进剩余讲次 | 一句话触发 `run_workflow` 双单元 6 并发提取、顺次无损合订、双向跨单元自动归位、质检与单讲 PDF 编译 |
| **阶段 3** | [04_verify_and_publish.md](./04_verify_and_publish.md) | 全部讲次跑完，收官出书 | 全局质检 + 跨单元收口 + 120s 短片精确核实清零待核实项 + 导出全书速查手册 + 一键编译全套单讲与全书合订本 PDF |

## 使用小贴士

- **直接整段复制**：每个提示词文件里都有一个完整的 ` ```markdown ... ``` ` 代码块，直接点代码块右上角“复制”即可整段粘贴进 Antigravity 对话框。
- **支持随时新开干净对话**：因为状态都持久化在 `course.yaml`、`.agent/rules/course-notes.md`、`notes/_parts/*.meta.json` 和 `notes/index.md` 中，每跑完几批都可以放心开一个全新的对话，直接贴 `03_batch_run.md` 或 `04_verify_and_publish.md` 无缝续接。
