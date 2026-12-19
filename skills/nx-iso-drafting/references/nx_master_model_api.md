# NX 主模型工程图的创建与验收

## 环境和任务

`resolve_nx_env.ps1 -Action Probe` 从安装环境、常见目录和注册表定位 NX 与 `run_journal.exe`。通过安装目录的 `ZNX_Template/NX_Template File/58ugs_drawing_templates_simpl_chinese.pax` 解析企业 A3 零件或装配模板。作业中的 `template_file` 必须指向同一文件。通过 `-NxVersion` 选择安装，API 差异在运行时探测。

所有 NX 批处理共用命名互斥体 `Global\NXDraw-Batch`。每次运行独占一个 GUID 工作目录。PowerShell 用 UTF-8 读写 JSON 和控制台日志，二进制产物按字节处理。Python CLI 使用 `sys.exit(main())`。NX 的 journal 宿主用 `nx_journal.py` 调用相同入口，成功时正常返回，失败时抛出异常，使宿主能向启动器传递错误。

## 双文档关系和标题栏

1. Extract 读取几何、实例路径、源模型及依赖指纹。Build 校验本次计划、上下文、输入路径和 SHA-256。每个计划特征需有唯一 ID。
2. 以 As Saved 模式加载组件。打开企业模板，读取标题栏表达式，在本次暂存目录执行 `SaveAs`。确认 Work Part 已换为新图纸后，以单位矩阵和 `MODEL` 引用集调用 `ComponentAssembly.AddComponent`。装配主模型的 `MODEL` 必须包含拟出图的组件实例。冷重开核对唯一根组件、主模型实际路径和 `MODEL` 引用集。
3. 在图纸副本中用 `CreateAssociativeText().GetObjectAttributeText` 将标题栏原有主模型字段重新关联至新组件。保留原有表格、单元格、字段周围文字以及图纸比例公式。模型须提供零件名称、代号、材料和重量；字段名可用模板认可的别名。
4. 仅保存图纸，使用 `SaveComponents.FalseValue`，关闭后从磁盘重开。检查组件真实路径与引用集，读取单元格公式及求值结果，验证字段与该组件的属性保持关联。

## 原生视图和标注

使用 `CreateBaseViewBuilder` 建立基准视图，按第一角法用 `CreateProjectedViewBuilder` 派生正交投影。全剖、半剖通过 `CreateSectionViewBuilder` 在指定父视图和特征位置创建。圆形详图使用父图纸空间中的中心与边界，详图使用自己的比例。启用隐线消除，将隐藏线线型设为不可见，并显式设定 0.25 mm 可见线宽。各视图的实测比例与观察方向由 `MapModelToDrawing` 投影独立基向量取得。刷新执行会话级撤销标记与 `session.UpdateManager.DoUpdate(mark_id)`。

跨页详图先在父页创建，再通过 NX 的视图转移接口移入目标页。转移完成后再创建标注。重开时独立读取纸张比例、详图比例、父视图及裁剪半径。排版与审图包含详图圆边界、父页索引字母和原生指引线。

多页装配从 58 模板复制图幅时，建图副本的明细栏只放在计划指定的首页。重开时核验各页实际明细栏归属及首页球标与物料行的对应关系。

原生倒角尺寸选取有共同端点的倒角斜边和实长相邻边。NX 孔标注构建器可用时，通过原型 `HolePackage` 和主模型实例建立关联。Extract 记录与主孔径吻合的唯一孔包及其通孔、盲孔深度、沉孔和螺纹参数。计划可用一条原生孔标注表达已验证的孔包深度。保存与重开时重读孔包标识和数值，并验收实际绘制文字。需要自定义尺寸偏差或接口不可用时，采用关联的单箭头孔径尺寸，从源孔特征读取附属尺寸，并用 NX 的 `<#B>`、`<#C>`、`<#D>` 控制符写入沉孔、锥沉或深度符号。用原生公差字段表达上下极限。

验收区分模板曲线和新增标注。保存重开时 NX 可以重新编号模板曲线。比较其几何指纹和数量，新增射线只有被计划中的原生 180° 角度尺寸关联且能追溯到模型圆边时才通过。带指引线的局部注释回读 `FilledArrow`、文本样式及关联源特征。

尺寸和符号以目标视图的投影曲线及其模型父面/边建立关联。每个视图按持久模型面标识索引投影曲线，再按实际实例身份消歧。尺寸线附着的符号保存到原生尺寸对象的关联；找不到唯一支承或回读不一致均阻止交付。弧定向矩阵用 `AskMatrixValues` 读取，局部弧心变换后才投到图纸。ISO 配合使用原生 LimitsAndFits 属性。中差模型的偏差按计划的绝对极限重算。

端面直径使用径向 builder 的 `IsHoleStyle` 从近侧圆周单箭头引出。剖视中的圆柱直径用两条真实轮廓测量，按原生箭头回读层位。分度圆的成员由实际投影孔和 GD&T 中共享的 PCD 尺寸共同确定，重开后核验唯一的 `BoltCircleCenterline` 及所有成员。

尺寸、符号和技术要求经过 NX 更新、图纸保存、关闭及重开后核对。各页视图的实际归属、比例、主模型、模板属性、尺寸极限与框格等记录于 `build_report.json`。图框、标题栏与技术要求区使用配置文件的图纸毫米坐标。[drafting_profile.json](../config/drafting_profile.json)

## 导出、发布和失败定位

通过 `PlotManager` 的 PrintPDF builder 对重开 PRT 的全部 DrawingSheets 调用 `SourceBuilder.SetSheets`，导出黑白矢量 PDF。启动器同时核对 journal 返回码、本次回执与报告的任务 ID、状态、错误和 PRT/PDF 的 SHA-256，随后用 Windows PowerShell 5.1 和 Windows.Data.Pdf 逐页栅格化。每页横向 A3 为 4961 × 3508 px。第一页使用作业指定的 PNG 文件名，后续依次加 `_p002`、`_p003`。报告记载每页、对应 sheet、文件名和哈希。

含中文路径的作业仍在指定目录生成日志和最终产物。对于只接受 ASCII 文件名的原生 CGM 转换器，启动器分配本次作业独占的 ASCII 临时目录。导出后按二进制字节复制 PDF 到交付暂存目录，随后清理转换临时文件。

各文件在同一卷暂存，复核完成后将整目录一次重命名发布。目标目录尚未存在时使用指定目录。已有目录时在其中新建 `nxdraw-<run_id>` 保存本次完整交付，实际路径见启动器的 `release_directory`。失败返回非零，详细错误与日志位于 `<WorkDir>/<run_id>/failure.json` 和 `console.log`，旧交付继续保留。
