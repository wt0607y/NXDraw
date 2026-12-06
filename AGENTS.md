# AGENTS.md — NXDraw Agent 操作指南

当你（任何 AI Agent）阅读或安装本仓库以执行 **Siemens NX ISO GPS 自动出图** 任务时，必须先完整阅读 [skills/nx-iso-drafting/SKILL.md](skills/nx-iso-drafting/SKILL.md)，并严格遵守以下不可突破的执行协议：

## 1. 核心架构红线

1. **双文档主模型（Master Model）分离**：图纸（`<PartName>_dwg1.prt`）与 3D 模型（`<PartName>.prt`）必须是两个独立文件；原 3D 模型与 `58图纸` A3 模板均严格**只读不修改**。
2. **模板与标题栏**：强制通过 `scripts/resolve_nx_env.ps1 -Action Probe` 解析目标 NX 版本下的 `ZNX_Template\NX_Template File\58A3-noviews-template.prt`（零件）或 `58A3-noviews-asm-template.prt`（装配）。**不得破坏或重建模板原有标题栏与属性链接**。
3. **四阶段不可跳步**：
   - **Stage 1**：`resolve_nx_env.ps1 -Action Extract`（只读提取装配关系、3D 近邻接触、特征树与包络 → `part_context.json`）。
   - **Stage 2**：依据 `references/iso_gps_decision_tree.md` 编写 `drawing_plan.json`（优先 `0Ⓜ` / `Ⓜ` + `CZ` + `ISO 22081:2021`），然后调用 `resolve_nx_env.ps1 -Action Layout` 自动计算 A3 比例与视图落位（**严禁人工估算比例或 2D 坐标**）。
   - **Stage 3**：调用 `resolve_nx_env.ps1 -Action Validate` 跑硬门禁；`error_count > 0` 时**严禁出图**，必须根据 `fix_hint` 修正后复验。
   - **Stage 4**：调用 `resolve_nx_env.ps1 -Action Build` 生成 `_dwg1.prt`、单色矢量 PDF 与 300 DPI 纯白底 PNG；**必须用图像查看能力实看 PNG** 并按 `references/visual_critic_checklist.md` 逐项复核，确认无碰撞与错误后才可交付。

## 2. 多版本 NX 与运行注意事项

- 兼容 **NX 12（内置 Python 3.6）至 NX 2606+**；所有脚本修改必须保持 Python 3.6+ 语法且零第三方依赖，JSON 读写显式 `encoding="utf-8"`。
- 同一时刻仅执行一个 NX 批处理任务；不得强杀用户正在运行的桌面 NX 进程。
- 不得以 `run_journal.exe` 退出码为 `0` 作为成功依据，必须核对 `extract_report.json`、`validation_report.json`、`build_report.json` 及实际 PNG 图像。
- Build 使用本次输入、从磁盘重开的 PRT 以及本次生成的 PDF 验证。旧交付目录保留，每次成功调用从启动器返回的 `release_directory` 取图纸和逐页 PNG。
