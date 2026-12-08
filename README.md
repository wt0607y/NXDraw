# NXDraw — Siemens NX ISO GPS 智能自动出图 Agent Skill

让 AI Agent 能够自主操作 **Siemens NX（兼容 NX 12 ~ NX 2606+）**，以**双文档主模型（Master Model）**方式读取装配配合关系与重要加工位置，加载企业 `58图纸` A3 模板，自动计算比例并生成符合最新 **ISO GPS** 标准（`ISO 8015 / 1101 / 2692 / 5458 / 5459 / 14405-1 / 286 / 22081:2021`）的工程图（独立 `_dwg1.prt` + 单色矢量 PDF + 300 DPI 审图 PNG）。

---

## 核心特性

1. **双文档主模型（Master Model）零污染**：
   - 原 3D 模型严格只读打开、永不修改或重保存（出图报告自动核验原模型 `mtime` 未变）。
   - 从 `58图纸` A3 模板（`58A3-noviews-template.prt` / `58A3-noviews-asm-template.prt`）创建独立图纸 `<PartName>_dwg1.prt`，以 `MODEL` 引用集挂载主模型，完整保留模板已链接的标题栏属性。
2. **多版本 NX 自动探测（NX 12 ~ NX 2606+）**：
   - [resolve_nx_env.ps1](skills/nx-iso-drafting/scripts/resolve_nx_env.ps1) 自动扫描本机已安装的 NX 版本，动态解析 `<NX安装目录>\ZNX_Template\NX_Template File\58ugs_drawing_templates_simpl_chinese.pax`；支持 `-NxVersion 12` / `-NxVersion 2606` 指定版本。
   - 全部 Python 脚本严格遵循 **Python 3.6+ 零第三方依赖**，即使机器未装外部系统 Python，也可直接借用 NX `run_journal.exe` 完成门禁校验与排版计算。
3. **三层装配理解与重要加工位识别**：
   - [nx_extract_context.py](skills/nx-iso-drafting/scripts/nx_extract_context.py) 结合 **递归子装配约束 + 3D 几何接触/间隙近邻探测 + 原生特征树（`HOLE PACKAGE` / `SYMBOLIC_THREAD` / `CSUNK_HOLE`）/表达式/面颜色**，即便面对无约束或导入的装配体，也能准确识别主贴合面、轴承位、定位止口、压装销孔、沉头通孔与螺纹孔系。
4. **最新 ISO GPS 与 `0Ⓜ` / `Ⓜ` 优先策略**：
   - 间隙通孔/沉头孔/间隙止口**优先采用零几何公差 `0Ⓜ`**（自动校验带宽、单向偏差、`MMVS` 装配间隙与 `LMC` 残余壁厚，禁止叠加冗余 `Ⓔ`）。
   - 成组孔系按 **ISO 5458:2018** 自动要求组合公差带 **`CZ`**；短轴（`L/D < 0.3`）严禁单独作为第一基准；轴承室、压装销孔、动密封、齿轮啮合中心距等红线特征**绝对禁用 `0Ⓜ`/`Ⓜ`**。
   - 通用未注公差采用最新 **ISO 22081:2021**（显式给出未注面轮廓度与未注线性尺寸值，拦截不存在的 `ISO 22081-mK` 写法）。
5. **A3 自动算比例（支持中间比例）+ 原生制图 + 视觉审图闭环**：
   - [layout_and_scale.py](skills/nx-iso-drafting/scripts/layout_and_scale.py) 按第一角视图关系与 A3 净区自动选取可行比例。比例序列、留白和间距读取 [drafting_profile.json](skills/nx-iso-drafting/config/drafting_profile.json)。分张计划按每个视图的 `sheet_id` 独立排布，PNG 每页一张，PDF 保留计划页序。
   - [nx_build_drawing.py](skills/nx-iso-drafting/scripts/nx_build_drawing.py) 直接创建原生 NX 尺寸、自动中心线、基准符号（`A/B/C`）、GD&T 框格（含原生 `∅`/`Ⓜ`/`CZ`/`Ⓟ`）与粗糙度，导出单色黑线矢量 PDF 并经 Windows 原生 PDF 引擎渲染 300 DPI 纯白底 PNG 供 Agent 视觉审图微调。

---

## 快速安装（给任何 AI Agent 使用）

### 方式 1：一键安装脚本（推荐，Windows PowerShell）

```powershell
git clone https://github.com/wt0607y/NXDraw.git
cd NXDraw
# 安装到 Antigravity 全局 skills 目录 (~/.gemini/config/skills/nx-iso-drafting)
.\install.ps1

# 如需安装到当前项目工作区 (.agents/skills) 或其他 Agent 目录：
.\install.ps1 -TargetDir "你的项目路径\.agents\skills"
```

### 方式 2：手动复制

将本仓库中的 `skills/nx-iso-drafting/` 整个文件夹复制到你的 Agent Skill 发现目录：
- **Antigravity**：`%USERPROFILE%\.gemini\config\skills\nx-iso-drafting` 或 `<workspace>\.agents\skills\nx-iso-drafting`
- **Codex / Claude Code / 其他兼容 `SKILL.md` 的 Agent**：复制到对应 `skills/nx-iso-drafting` 目录即可；克隆仓库本身时，根目录 [AGENTS.md](AGENTS.md) 也会自动引导 Agent 读取规范。

---

## 目录结构

```text
NXDraw/
├── README.md                                  # 项目总览与安装说明
├── AGENTS.md                                  # 面向 AI Agent 的直接上手协议
├── install.ps1                                # 一键安装 Skill 脚本
├── .github/workflows/ci.yml                   # GitHub Actions 离线单测与 7 套黄金案例自动回归
├── tests/                                     # 离线反例、NX 样件 journal 和双版本实机回归入口
└── skills/
    └── nx-iso-drafting/
        ├── SKILL.md                           # 主控流程与四阶段强制状态机
        ├── agents/openai.yaml                 # Skill 元数据
        ├── config/drafting_profile.json       # 多版本 NX、58图纸 A3 模板、比例与 ISO 22081 配置
        ├── references/
        │   ├── standard_isolation_iso_vs_asme.md # ISO GPS vs ASME Y14.5 vs 旧国标隔离红线与排雷
        │   ├── iso_gps_decision_tree.md       # ISO GPS 决策树（0M/M/L/R、CZ、ISO 14405、ISO 22081）
        │   ├── part_family_view_and_notes_guide.md # 六大零件族视图分工与 ISO 22081 工艺技术要求词库
        │   ├── syntax_and_layout.md           # 附着语法、视图分工、A3 自动比例与四象限排版
        │   ├── nx_master_model_api.md         # 双文档 Master Model 与 NX 12~2606 API 规范
        │   └── visual_critic_checklist.md     # 8 项多模态视觉审图清单
        ├── schemas/
        │   ├── part_context.schema.json       # Stage 1 装配与加工语义 Schema
        │   └── drawing_plan.schema.json       # Stage 2 标注方案 Schema
        ├── scripts/
        │   ├── resolve_nx_env.ps1             # 多版本 NX 与 58 A3 模板自动探测及批处理运行器
        │   ├── render_pdf_to_png.ps1          # Windows 原生 WinRT 300-DPI PDF->PNG 渲染器
        │   ├── extract_atlas_pages.ps1        # 工程图图集 PDF 页码批量切图脚本（用于扩展案例库）
        │   ├── match_examples.py              # Stage 2 黄金案例按特征标签 Few-Shot 检索器
        │   ├── nx_extract_context.py          # Stage 1 只读三层装配语义提取器
        │   ├── layout_and_scale.py            # Stage 2 A3 自动比例与四象限避让引擎
        │   ├── validate_plan.py               # Stage 3 确定性 ISO GPS 硬校验门禁
        │   ├── nx_build_drawing.py            # Stage 4 编排和重开对账
        │   ├── nx_views.py / nx_geom_map.py   # 原生视图、剖切与源几何识别
        │   ├── nx_annotations.py / nx_compat.py # 标注与跨版本适配（实机验证 NX 12 / NX 2606）
        │   └── nx_export.py                   # 多页 PDF 导出
        └── examples/
            ├── catalog.json                   # 13 套黄金案例轻量检索索引（Stage 2 按需加载 Top 1~2）
            ├── 01_joint_housing/              # 回转关节壳体（0M+CZ、轴承室 H7 E）
            ├── 02_robot_leg_link/             # 长连杆（双孔中心距 TED、两孔对称）
            ├── 03_mounting_plate/             # 安装板（矩形阵列孔系）
            ├── 04_stepped_shaft/              # 阶梯传动轴 LJT03.17（公共基准 A-B、键槽、4:1 越程槽、开放链）
            ├── 05_thin_wall_cover/            # 非刚性薄壁端盖（ISO 10579-NR Ⓕ+(SA)、全周 UZ 轮廓度）
            ├── 06_gearbox_housing/            # 压铸减速箱体（阶梯剖、基准目标 A1/A2/A3、ISO 双独立叠放框格）
            ├── 07_reducer_subassembly/        # 谐波关节装配图（A3_ASM_58、球标、明细栏、H7/k6 配合）
            ├── 08_cylindrical_spur_gear/      # 圆柱直齿轮 LJT01.01（齿轮参数表、端面跳动、开放轴向链）
            ├── 09_bevel_gear_shaft/           # 锥齿轮轴 LJT03.21（渗碳淬火 HRC、双轴承 A-B、顶锥/背面跳动）
            ├── 10_triplex_sprocket/           # 多排链轮 LJT04.07（参考总宽破除封闭链、简化齿形）
            ├── 11_cast_iron_bracket/          # 灰铸铁支架 LJT05.11（肋板不剖、锪平孔 0M+CZ、垂直度）
            ├── 12_cast_valve_body/            # 铸铁阀体 LJT06.13（90° 锥阀座配研 Ra0.8、法兰 PCD 0M+CZ）
            ├── 13_cross_axis_gearbox/         # 正交轴箱体 LJT06.25（阶梯剖、正交/同轴轴承孔、纠正原图笔误）
            └── negative_cases.md              # 10 条致命错题本
```

---

## 快速自检命令

```powershell
# 1. 探测本机 NX 版本与 58图纸 A3 模板
powershell -NoProfile -ExecutionPolicy Bypass -File skills\nx-iso-drafting\scripts\resolve_nx_env.ps1 -Action Probe

# 2. 若本机已安装系统 Python 3.6+，可直接运行门禁自检与黄金样板验证：
python skills\nx-iso-drafting\scripts\validate_plan.py --self-test
python skills\nx-iso-drafting\scripts\validate_plan.py `
  --context skills\nx-iso-drafting\examples\01_joint_housing\input_context.json `
  --plan skills\nx-iso-drafting\examples\01_joint_housing\expected_plan.json
python skills\nx-iso-drafting\scripts\layout_and_scale.py --self-test
```

> 若本机未安装独立 Python，`resolve_nx_env.ps1 -Action Validate / Layout` 会自动调用 NX 内置 `run_journal.exe` 运行上述脚本。

离线完整回归和实机三样件回归可在仓库根目录执行。实机脚本要求使用尚未存在的输出目录，自动创建可重建的 PRT、提取上下文、绑定真实源边，再经 Layout、Validate、Build 交付每张图。

```powershell
python -m unittest discover -s tests -v
.\tests\run_drawing_matrix.ps1 -NxVersion 12 -OutputDirectory C:\NXDrawRuns\nx12-first
.\tests\run_drawing_matrix.ps1 -NxVersion 2606 -OutputDirectory C:\NXDrawRuns\nx2606-first
```
