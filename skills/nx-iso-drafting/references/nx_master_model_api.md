# Siemens NX 双文档主模型（Master Model）与多版本 API 规范

适用版本：**NX 12（内置 Python 3.6）至 NX 2606+（连续发布版本）**。

---

## 1. 双文档主模型铁律（原模型只读不污染）

1. **文件关系**：
   - 主模型：`<PartDir>\<PartName>.prt`（严格只读打开，**绝对不执行 Save**）。
   - 独立图纸：`<OutDir>\<PartName>_dwg1.prt`（由 `58A3-noviews-template.prt` 或 `58A3-noviews-asm-template.prt` 新建）。
   - 图纸文件通过 `FileNew.MasterFileName`（模板 `UsesMasterModel="Yes"`）自动或显式以 `MODEL` 引用集将主模型作为组件挂载。
2. **禁止污染源模型**：
   - 不得在 Stage 1 中往原模型面写入并保存 `AI_FEAT_ID`；
   - 不得为了出图在原模型里强行创建 3D PMI 再保存原模型；
   - 特征标识完全通过**几何指纹**（`type`, `is_internal`, `diameter_mm`, `axis/normal`, `centroid`, `area_mm2`, `depth_mm`, `feature_name`）在 Stage 1 与 Stage 4 之间确定性重匹配。
3. **标题栏保护**：
   - `58A3-noviews-template.prt` 与 `58A3-noviews-asm-template.prt` 内的标题栏、图框和属性链接均已按企业标准配置完成，脚本不得修改或删除模板原有表格与图纸属性公式。

---

## 2. 多版本安装与 `58图纸` A3 模板自动解析

通过 [resolve_nx_env.ps1](../scripts/resolve_nx_env.ps1) 自动解析：
1. 若用户显式指定 `-NxVersion`（如 `12` 或 `2606`），优先匹配该版本安装目录；
2. 否则按优先级查找：环境变量 `UGII_BASE_DIR` → 注册表/常见安装目录（`C:\Program Files\Siemens\NX*`、`D:\Program Files\Siemens\NX*`、`E:\Program Files\Siemens\NX*`）；
3. 在 `<NX_ROOT>\ZNX_Template\NX_Template File\` 下读取 `58ugs_drawing_templates_simpl_chinese.pax`：
   - 零件图匹配 `<Presentation name="A3 - 58">` → `58A3-noviews-template.prt`；
   - 装配图匹配 `<Presentation name="A3 - 装配 58">` → `58A3-noviews-asm-template.prt`；
   - 若 `.pax` 路径存在而 XML 解析失败，直接回退到上述精确文件名并校验 `Test-Path`。

---

## 3. NX 12 与 NX 2606+ Python 兼容性铁律

1. **语法下限 Python 3.6**：
   - 禁止海象运算符 `:=`、`match/case`、`str | None`、内置泛型 `list[str]`；
   - 统一使用 `typing.Optional`、`typing.List`、`typing.Dict`、`typing.Tuple` 与 Python 标准库；
   - JSON 与文本读写**必须**显式 `encoding="utf-8"`（NX 12 在中文 Windows 下默认代码页常为 CP936）。
2. **运行时特性探测（禁止硬编码版本号分支）**：
   - **FileNew 主模型建图**：使用 `session.Parts.FileNew()`，设置 `TemplateFileName`、`UseBlankTemplate = False`、`ApplicationName = "DrawingTemplate"`、`RelationType = "master"`、`UsesMasterModel = "Yes"`、`MasterFileName = master_part_path`、`NewFileName = output_dwg_path`、`Units = NXOpen.Part.Units.Millimeters`。对跨版本差异属性均使用 `if hasattr(file_new, "...")` 保护。
   - **Drafting 视图与剖视**：
     - 基础视图：`work_part.DraftingViews.CreateBaseViewBuilder(NXOpen.Drawings.BaseView.Null)`；
     - 投影视图：`CreateProjectedViewBuilder(NXOpen.Drawings.ProjectedView.Null)`；
     - 剖视图：优先探测 `CreateSectionViewBuilder` / `CreateSimpleSectionLineBuilder`（NX 12）或新版 `SectionViewBuilder`（NX 2606+），通过 `hasattr` 适配；
     - 局部放大视图：`CreateDetailViewBuilder` 并显式设置独立的 `Scale.Numerator / Denominator`。
   - **视图隐藏线与相切边关闭**：
     - 通过 `view_builder.Style.ViewStyleHiddenLines.Hiddenline = NXOpen.Preferences.HiddenLineOption.Invisible` 与 `ViewStyleSmoothEdges.SmoothEdge = False`（兼容探测 `HiddenLines` / `SmoothEdges` 属性名）。
   - **3D 几何指纹 → 2D Drafting 对象映射**：
     - 在图纸零件的组件 Occurrence 空间中获取主模型组件 `master_comp`，遍历其 Occurrence 面/边并按几何指纹匹配 `feat_id`；
     - 在指定视图中，借助 `uf.View.AskVisibleObjects(view.Tag)` 或 `DraftingCurve` 所属源边/源面反查 `feat_id` 对应的 2D 投影曲线或轮廓点；
     - 若某特征在特定视图中无直接 2D 边（如剖切产生的虚拟轮廓曲线），按视图投影矩阵把 3D 特征质心/端面点投影到图纸空间坐标作为挂接锚点，并在 `build_report.json` 中记录 `fallback_anchor`，绝不静默伪造成功。
   - **Builder 生命周期**：所有 Builder 必须放在 `try ... finally: builder.Destroy()` 中释放，防止 NX 会话内存泄露。
3. **批处理调用约定**：
   - 使用 `resolve_nx_env.ps1` 包装 `run_journal.exe`：隔离 `$env:UGII_TMP_DIR`、设置 `$env:UGII_BACKGROUND_URL = 'none'`、通过 UTF-8 JSON 任务文件（环境变量 `NX_DRAFTING_JOB_JSON`）传参，避免中文路径与 PowerShell 引号转义损坏。
   - 同一时刻只运行一个 NX 批处理，不强制终止用户桌面已打开的 NX 进程。

---

## 4. 单色高 DPI 审图导出管线

1. 使用 `work_part.PlotManager.CreatePrintPDFbuilder()` 输出单色矢量 PDF：
   - `Colors = NXOpen.PrintPDFBuilder.Color.BlackOnWhite`（确保纯白底 `#FFFFFF`、纯黑线，符合 ISO 128 线宽）；
   - `Widths = NXOpen.PrintPDFBuilder.Width.CustomThreeWidths` 或 `StandardWidths`；
   - `SourceBuilder.SetSheets([active_sheet])`。
2. 审图 PNG 生成顺序（任一可用即自动转换 300 DPI PNG）：
   - 优先 `pdftoppm -png -r 300` / `pypdfium2` / `fitz (PyMuPDF)` 将单色 PDF 栅格化为纯白底 PNG；
   - 若本机未装 PDF 转图工具，则退回 NX 自带的 `export_ugdwgimages.exe` 或 `uf.Disp.CreateImage(..., PNG)`，并在 `build_report.json` 中注明来源，供 Agent 直接通过 `read_file` 审查图纸。
