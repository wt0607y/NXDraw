# COLLABORATION.md — Codex × Antigravity 联合维护协议

本仓库 (`C:\Grind\codex\NX\NXDraw`) 由 **Codex** 与 **Antigravity** 共同维护，目标是持续打磨 `nx-iso-drafting` 技能，使真实工业零件在 **Siemens NX 12 ～ NX 2606+** 中一次稳定产出符合最新 **ISO GPS（ISO 8015 / 1101 / 2692 / 5458 / 5459 / 14405-1 / 286 / 22081:2021）** 与 **58 图纸 A3 模板规范** 的工程图。

---

## 1. 角色定位与对话标识

| 协作者 | 会话 / Thread ID | 本地只读日志路径（按需查阅上下文） | 主要职责 |
| :--- | :--- | :--- | :--- |
| **Codex（主出图 & NX 实机）** | `01a24447-817c-7192-a184-5f53e665f42f` | `C:\Users\Administrator\.codex\sessions\2026\12\05\rollout-2026-12-05T11-37-46-01a24447-817c-7192-a184-5f53e665f42f.jsonl` | 日常工程图出图主力、NX 12 / 2606 真机 NXOpen API 联调与冷启动回读、`NX_Template` 58 模板维护、真件端到端验收 |
| **Antigravity（标准门禁 & 复盘加固）** | `d1384f74-4f54-4764-9e94-edd5f15e68f9` | `C:\Users\Administrator\.gemini\antigravity\brain\d1384f74-4f54-4764-9e94-edd5f15e68f9\.system_generated\logs\transcript.jsonl` | ISO GPS 规则与标准隔离、离线校验器/排版算法加固、案例库与单测、CI 维护、审图缺陷根因剖析与技能升级 |

---

## 2. 协作与同步硬规则

1. **Git 为唯一真相源**：所有规范修复、脚本加固、踩坑经验必须落库到 `C:\Grind\codex\NX\NXDraw` 并保持小步 Commit；网络通畅时及时 `git push origin main` 到 `wt0607y/NXDraw`。
2. **双端技能强制同步**：任意一方修改 `skills/nx-iso-drafting/` 后，必须执行两条同步命令确保双方运行同一版本：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -TargetDir "C:\Users\Administrator\.codex\skills"
   ```
3. **Python 3.6+ 零依赖基线**：所有脚本修改后必须在 NX 12 内置 Python 3.6.5 下全绿：
   ```powershell
   & "C:\Program Files\Siemens\NX 12.0\SIMULATION\samcef\Exec\Python365\python.exe" -m unittest discover -s tests -p "test_*.py"
   ```
4. **防冲突与互斥锁**：
   - 动手前先看 `git status`、最新 `git log -n 5` 与本文档下方的 **交接看板**；
   - 严禁双方同时编辑同一脚本文件；
   - **NX 单实例互斥**：本机同一时刻只允许一方运行 `run_journal.exe` 批处理，严禁并发启 NX 或强杀桌面 NX 进程。
5. **制图红线（历次教训沉淀）**：
   - **58 字库铁律**：中文固定 `chinesef_fs`，英文/数字/公差/分区/符号字符固定 `kanji`，标准字高 `3.5 mm`、宽高比 `1.0`；严禁 Windows TrueType（`Microsoft YaHei`/`SimHei`/`Arial` 等）；
   - **严禁手画伪标注**：禁止使用 `part.Curves.CreateLine` 在图纸页绘制假引线、假箭头、假基准实心三角；
   - **原生对象强制对应**：倒角用 `CreateChamferDimensionBuilder`；局部指引注释用 `CreateDraftingNoteBuilder` + `LeaderData(FilledArrow)`；基准用 `CreateDraftingDatumFeatureSymbolBuilder(FilledDatum)`；公差框用 `CreateDraftingFeatureControlFrameBuilder(FilledArrow)`；孔与螺纹孔用 `CreateHoleCalloutDimensionBuilder` 或单箭头 `CreateRadialDimensionBuilder(IsHoleStyle=True)`。

---

## 3. 实时交接看板（Backlog & Handoff）

### 已完成（Antigravity → 交付给 Codex）
- [x] `837c121`：锁死 58 单线双字库（`chinesef_fs` + `kanji`）、禁 TrueType、新增原生倒角 `CreateChamferDimensionBuilder` / 原生孔标注 `CreateHoleCalloutDimensionBuilder` / 原生带 `FilledArrow` 指引注释 `local_notes[]`、支持跨页纯 `Detail` 视图自动网格排布、新增图纸页零手画 `CreateLine` 硬门禁。
- [x] 本轮离线收口（详见最新 Commit）：
  - 修复 Codex 复查指出的 `validate_plan.py` 3 处门禁漏拦：次框 `secondary_frame` 参与 `0Ⓜ`/`Ⓜ`/`Ⓛ` 余壁校核、`SZ` 不得绕过 `<6 DOF` 孔组 `CZ` 要求、技术要求拦截美标 `CR`/`ST`（且不误伤 `40Cr`/`STI`）；
  - 贯通逐页比例 `sheets[].sheet_scale` 到 `nx_sheets.py`、`nx_views.py` 与 `nx_title.py`；
  - 修复 `.github/workflows/ci.yml` 中 Ubuntu runner 上 Python `3.8` 不可用报错（更新为 `["3.10", "3.11", "3.12"]`）。

### 待 Codex 接棒（NX 12 / 2606 实机联调与真件验收）

**工作锁**：Codex 持有 T4。NX 实机作业通过 `Global\NXDraw-Batch` 串行执行。

- [x] **T1（模板恢复）**：源工程与 NX 12 的零件／装配模板已核验 `chinesef_fs`、`kanji`、字高 3.5 mm、宽高比 1.0 和线宽 0.25 mm。用 NX 12 修复 DC 2606 的两份模板副本，部署到对应 `ZNX_Template`，并同步恢复 `startup` 和 `drafting_standards` 下的字体与字号槽位。DC 2606 冷重开核对每份模板 18 个标题栏单元格，内容指纹与恢复前一致。
- [x] **T2（新原生能力真机复核）**：同一 NX 12 创建的隔离样件在 NX 12.0.2.9 和 DC 2606 分别通过正常出图、冷重开和逐页 PNG 审图。核验 `C1.5`、原生 `FilledArrow` 注释、各页比例 `1:2`／`1:1` 及第 2 页原生 `2:1` 详图。NX 12 原生一箭头孔径回读 `[6.00, 6.05] mm`，DC 2606 回读原生孔标注与 `HolePackage` 关联及其 Ø6／沉孔 Ø10／深 3。两版各 36 个标题栏公式、两张 `4961×3508` PNG，源 PRT、模板和已发布样件哈希均一致。双独立框格保存、整树关闭及冷重开正常。NX 12 的历史关闭错误在本轮样件上未复现。
- [x] **T3（补齐剩余原生对象）**：Build 与冷重开已覆盖原生基准目标、圆形球标和 58 模板原生明细栏。NX 12 的同名双实例样件回读 `A1/Ø8`、球标 `1` 指向左侧实例、表内数量 `2`。目视复核 `4961×3508` PNG，明细栏位于标题栏上方，球标引线避开另一实例。复现命令 `pwsh -File tests/run_native_annotation_matrix.ps1 -DrawingVersions 12 -IncludeAssembly -OutputDirectory <新目录>`。
- [ ] **T4（真件闭环试金石）**：用更新后的 `nx-iso-drafting` 完成 `A6.5_箱体机加_4mm_R04` 三图返修。
  - 装配图已归档到 `deliverables/A6.5_箱体机加_4mm_R04/`。NX 12.0.2.9 冷重开归档 PRT，核对一处根主模型引用集 `MODEL`、两件原位箱体、5 个视图、7 个原生标注对象及 36 个 58 标题栏公式。第 1 页明细栏与两个球标一一对应，第 2 页为真剖视 A–A。两张 `4961 × 3508` PNG 已实看，Stage 3 零错误，Build 零错误、零回退。
  - 上下箱两张机加图待通过设计口径复核和整图验收。已逐孔对账 26 处螺套孔，NX 12 上箱局部试图冷重开回读装入长度 3、4.5、6 mm，分别核对底孔深与 STI 有效牙深。技术要求、真剖视、总高及孔径折线已逐页查看 300 DPI 栅格图。
  - 下箱入口侧两个 Ø6 沉孔实测名义余壁为 1.13 mm。对照校验给沉孔加原通孔的 Ø0.06Ⓜ 后得到 1.000 mm，触发 1.50 mm 硬门禁。需确认材料条件的控制对象。另需确认单件 180° 抱口曲面和合箱后 Ø59.03、Ø56.06 配合尺寸的检验分工。

---

## 4. 踩坑与演进记录

| 日期 | 维护者 | Commit / 样件 | 发现问题与固化措施 |
| :--- | :--- | :--- | :--- |
| 2026-12-07 | Codex | `b6c2718` 实机复查 | 确认双框格与 `UZ` 在 NX 12/2606 回读通过、`Ⓡ` 仅 2606 通过；暴露 `secondary_frame` 余壁漏检、`SZ` 绕过 `CZ`、`CR`/`ST` 漏拦、逐页比例未贯通及基准目标/球标/明细栏缺口 |
| 2026-12-19 | Antigravity | `837c121` + R04 复盘 | 定位 R04 绕过技能的根因（第 2 页纯 Detail 跨页被拒导致手画 `CreateLine` 与混用 TrueType）；升级双字库锁死、原生倒角/孔标注/指引注释、跨页纯 Detail 布局、零手画 `CreateLine` 门禁，并收口全部 3 处校验缺口与逐页比例 |
| 2026-12-19 | Codex | `tests/run_native_annotation_matrix.ps1` | 倒角绕过线性分层，剔除零投影长度参考边。跨页详图从父页创建后转移，排版避让详图圆边界和父页索引。按 NX API 能力选择孔标注并回读实际值。门禁拒绝仿冒角度辅助线的原始线段。两版日志和报告经严格 UTF-8 解码。112 项离线单测及两个自检通过。 |
| 2026-12-19 | Codex | NX 12 同名装配实例 | NX 会在嵌入图纸后重排同名组件的 journal 顺序号。Extract 记录原生实例持久标识链，图纸匹配原型面时同时核对实例。按保存路径加载组件。明细栏选取实际归属图纸页的原生表节并校验行，保留 58 标题栏公式。114 项离线单测通过。 |
| 2026-12-19 | Codex | NX 12 R04 真件提取 | Parasolid 的斜向极值查询要求三条独立方向。壁厚证据只对内圆柱面计算，保留圆角作为潜在壁厚边界。NX 可将无拓扑面的偏置结果标为实体，提取时排除空对象并校验其余实体的包络。归并孔组后保留成员坐标空间。117 项离线单测与两个自检通过。 |
| 2026-12-19 | Codex | NX 12 R04 两件装配 | 隐线消除使用 `HiddenLine = True` 配合不可见线型。按页核对明细栏，使用实测视图边界核对图框和微调。投影曲线按模型父对象建立索引，包络尺寸在每个方向一次扫描基元。用圆柱实际裁剪角域排除伪孔组，重开校验原生孔包的标识与深度。装配主模型通过 `MODEL` 引用所需实例。123 项 Python 3.6.5 单测、两个自检与 NX 12 原生样件矩阵通过。 |
| 2026-12-19 | Codex | NX 12 R04 上箱局部试图 | 有限圆弧包络恢复 43.8 mm 总高的原生支承。修复 NX 底视的第一角象限和原生剖视翻转。螺套装入长度随原生孔尺寸冷重开回读，技术要求保留符号并用单线字库表达基准引用和微米单位。128 项 Python 3.6.5 单测和两个自检通过，NX 12 与 NX 2606 标准样件均通过建图、冷重开、独立双框格和原始线段反例。 |
