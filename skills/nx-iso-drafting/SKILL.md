---
name: nx-iso-drafting
description: >-
  使用 Siemens NX（兼容 NX 12 至 NX 2606+）以双文档主模型（Master Model）方式自动生成符合最新 ISO GPS 标准（ISO 8015 / 1101 / 2692 / 5458 / 5459 / 14405-1 / 286 / 22081:2021）的工程图。自动读取装配配合关系与重要加工位置，优先采用零几何公差（0Ⓜ）与最大实体要求（Ⓜ），强制加载“58图纸”A3 模板并自动调整比例（支持中间比例），通过确定性校验门禁与视觉审图闭环交付独立图纸 PRT 与 PDF。用于 NX 自动出图、GD&T 标注方案与装配语义出图，不用于 3D 参数化建模或标准环境打包。
---

# NX ISO GPS 智能自动出图（双文档主模型）

为单个零件或装配件生成**独立图纸文件**（`<PartName>_dwg1.prt`）及单色矢量 PDF / 高清审图 PNG，严格保持原 3D 模型**只读不污染**，图纸符合最新 ISO GPS 标准与工厂 `58图纸` A3 模板规范。

## 职责边界

- **本 Skill 负责**：从装配体/零件提取配合语义与重要加工位置 → 制定 ISO GPS（`0Ⓜ` / `Ⓜ` 优先、ISO 22081:2021 未注公差）标注方案 → 确定性门禁校验 → 用 `58图纸` A3 模板按**双文档主模型（Master Model）**建图、自动算比例与防碰撞排版 → 视觉审图微调闭环。
- **不包含**：3D 建模/改模用 `nx-parametric-modeling`；模板维护与打包用 `nx-template`；插件开发用 `nx-tool`。

> **关键术语对齐**：在 Siemens NX 中，**“图纸和模型是两个独立 `.prt` 文件（图纸以组件方式引用模型 `MODEL` 引用集）”称为主模型方式（Master Model）**，对应 `58图纸` 模板的 `关系: 引用现有的`（`UsesMasterModel="Yes"`）。严禁将图纸页直接写入原 3D 模型 `.prt`，也严禁为了出图而保存/修改原模型文件。

## 固定约定

1. **指定 A3 模板（不改动已链接标题栏）**：
   - 自动探测当前/目标 NX 安装目录下的 `ZNX_Template\NX_Template File\`，优先读取 `58ugs_drawing_templates_simpl_chinese.pax`：
     - 零件图：`A3 - 58` → `58A3-noviews-template.prt`
     - 装配图：`A3 - 装配 58` → `58A3-noviews-asm-template.prt`
   - 模板标题栏与属性链接已做好，**不得重建或覆盖标题栏**，仅在排版时将标题栏区域作为禁放障碍区避让。
2. **多版本兼容（NX 12 ~ NX 2606+）**：
   - 支持本机多版本 NX 自动探测（优先按用户指定版本，否则读取 `UGII_BASE_DIR` 或扫描 `Siemens\NX*`）。
   - 所有 Python 脚本保持 **Python 3.6+ 零第三方依赖**，通过运行时特性探测（`hasattr` / `try-except`）兼容 NX 12 与 NX 2606+ API 差异。
3. **自动调整比例（支持中间比例）**：
   - 比例不由大模型拍脑袋估算，而是由 [layout_and_scale.py](./scripts/layout_and_scale.py) 按 A3 可用净区、视图投影尺寸及外置标注带宽**确定性计算**，优先标准 ISO 5455 序列并允许常用中间比例（见 [drafting_profile.json](./config/drafting_profile.json)）。
4. **最新 ISO GPS 与 `0Ⓜ` / `Ⓜ` 优先**：
   - 第一角画法（`ISO_FIRST_ANGLE`）、默认独立原则（`ISO 8015`）、最新通用未注公差（`ISO 22081:2021`，必须显式给出未注轮廓度与未注线性尺寸值，禁止编造 `ISO 22081-mK`）。
   - 间隙通孔/沉头孔/间隙止口**优先 `0Ⓜ`**（合并位置公差至尺寸带并校核 `MMVS` 与 `LMC` 残余壁厚）；轴承室/压装销/啮合中心距/动密封等红线特征**绝对禁用 `0Ⓜ`/`Ⓜ`**。

## 四阶段强制闭环工作流

开始前先按需阅读参考文档，不跳步、不绕过门禁：

### Stage 0 · 环境与模板探测
- 运行 [resolve_nx_env.ps1](./scripts/resolve_nx_env.ps1)（支持 `-NxVersion 12` / `-NxVersion 2606` 或自动探测）定位 `run_journal.exe` 与 `58A3-noviews-template.prt` / `58A3-noviews-asm-template.prt`。
- 确认输入模型/装配路径、目标自制件名称、输出目录（不得覆盖原模型或旧版图纸）。

### Stage 1 · 装配语义与重要加工位置提取（原模型只读）
- 阅读 [nx_master_model_api.md](./references/nx_master_model_api.md) 了解双文档与只读提取约定。
- 通过 `resolve_nx_env.ps1 -Action Extract` 调用 [nx_extract_context.py](./scripts/nx_extract_context.py)，从总装或单零件提取 `part_context.json`（符合 [part_context.schema.json](./schemas/part_context.schema.json)）：
  - **三层装配理解**：递归子装配约束 + **3D 几何接触/同轴/间隙近邻探测**（即使无约束/STEP 装配也能识别轴承位、止口、通孔、压装销、贴合面）+ 原生特征树/表达式/面颜色语义。
  - **几何指纹绑定**：为每个特征记录类型、内外属性（`is_internal`）、法向/轴向、直径、深度、质心、面积、最小边距、PCD 阵列信息，**不修改原 `.prt`**。

### Stage 2 · ISO GPS 工程决策与 A3 比例/排版规划
- 阅读 [iso_gps_decision_tree.md](./references/iso_gps_decision_tree.md)、[syntax_and_layout.md](./references/syntax_and_layout.md) 及 [negative_cases.md](./examples/negative_cases.md)。
- 基于 `part_context.json` 做出工程决策，生成 `drawing_plan.json`（严格符合 [drawing_plan.schema.json](./schemas/drawing_plan.schema.json)）：
  - 3-2-1 基准选择（仅选真实功能配合面；短轴 `L/D < 0.3` 严禁单独做第一基准）；
  - `0Ⓜ` / `Ⓜ` / `CZ` / `Ⓟ` / `Ⓔ` 分配与 `MMVS` / `LMC` 残余壁厚校核；
  - 完整尺寸链（外形总尺寸、所有重要加工位尺寸与深度、TED 方框、无封闭尺寸链）；
  - 视图分工（隐藏线/相切边关闭，内部台阶与轴承室用剖视图，微小槽/特征配独立比例局部放大视图）。
- 运行 [layout_and_scale.py](./scripts/layout_and_scale.py) 计算最优 A3 比例（自动写入 `sheet_scale` 与各视图落位中心 `sheet_layout`），不手工猜测坐标或比例。

### Stage 3 · 确定性硬校验门禁（Zero-Bypass Gate）
- 运行 [validate_plan.py](./scripts/validate_plan.py)（本机无系统 `python` 时，可通过 `resolve_nx_env.ps1 -Action Validate` 借用 NX 内置 Python 运行）：
  - 校验红线拦截、`0Ⓜ` 带宽与 `MMVS/LMC`、`CZ` 组合公差带、`diameter_zone` 语法、短轴基准、TED 闭环、ISO 22081 合规性、外形总尺寸与粗糙度完整性。
- **返回码非 `0` 时严禁进入 Stage 4**；按 `issues[].fix_hint` 回退 Stage 2 修正（最多自动重试 3 轮，超限则暂停向用户确认工艺边界）。

### Stage 4 · 双文档 Master Model 自动出图与视觉审图闭环
- 通过 `resolve_nx_env.ps1 -Action Build` 调用 [nx_build_drawing.py](./scripts/nx_build_drawing.py)：
  - 从 `58A3-noviews-template.prt` 新建 `<PartName>_dwg1.prt`；
  - 以 `MODEL` 引用集添加主模型组件（不修改原模型）；
  - 应用自动计算的 A3 比例，生成主视/投影/剖视/局部放大视图并清理隐藏线与相切边；
  - 将 3D 几何指纹映射到 2D 视图投影边，按四象限避让坐标挂接 Drafting 尺寸、基准符号、GD&T 框格、粗糙度与 ISO 22081 技术要求；
  - 输出单色黑线矢量 PDF 与 300+ DPI 纯白底 PNG（供审图），并落盘结构化执行报告 `build_report.json`。
- 用 `read_file` 直接查看导出的 PNG，按 [visual_critic_checklist.md](./references/visual_critic_checklist.md) 逐项核查 8 项指标：
  - 若检出排版碰撞或视图比例不当：生成 `layout_patches.json` 回跑微调重绘（最多 2 轮）；
  - 若检出工程标注缺陷：回退 Stage 2 修正并把新错例记录到 [negative_cases.md](./examples/negative_cases.md)。

## 交付清单与验证底线

最终交付应包含：
1. 独立图纸文件 `<PartName>_dwg1.prt`（确认以 Master Model 引用原模型且原模型修改时间未变）；
2. 单色矢量 PDF 与高分辨率审图 PNG；
3. `part_context.json`、`drawing_plan.json`、`validation_report.json`（`error_count == 0`）、`build_report.json`；
4. 简要中文工程说明（基准理由、`0Ⓜ`/`Ⓜ` 校核摘要、最终 A3 比例、仍需人工复核的特殊特征或 NX API 降级项）。

**严禁事项**：不得在未核验 `build_report.json` 和实际导出图纸图像的情况下宣称出图成功；`run_journal.exe` 退出码为 `0` 不等于日志内无报错。
