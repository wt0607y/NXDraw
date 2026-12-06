# 多模态视觉审图清单与微调指令规范（Stage 4 闭环）

在 Stage 4 导出纯白底单色审图 PNG 后，Agent 直接调用 `read_file` 查看候选图纸 PNG（若有同族黄金样板图 `ref.png` 则一并读取对比），逐项核查以下 **8 项必检清单**，严禁仅凭口头印象放行。

## 8 项必检清单

1. **`[ZERO_COLLISION]` 零碰撞与留白**：
   - 是否存在尺寸文字压线、公差框格互压、基准符号重叠、标注侵入实体内部或剖面线区域？
   - 尺寸线进入投影轮廓、短链错层、孔径折线横穿尺寸带或与相邻尺寸线并成一笔均驳回。核对 `linear_readback`、`stroke_conflicts` 和实际 PNG。
   - 所有视图和标注是否与 A3 图框、右下角**58 模板标题栏**、技术要求区保持 `>= 8~10 mm` 净空？
2. **`[SCALE_AND_BALANCE]` A3 比例与构图**：
   - 自动选用的比例是否适中（图面不过小留白过多，也不过大拥挤）？
   - 视图间对齐关系（主视/剖视/俯视第一角投影对齐）是否正确？
3. **`[ARROW_SYNTAX]` ISO 1101 附着语法与箭头规范**：
   - 以实际文字、方框和纸面跨度为准，空间够时的窄尺寸折线一律驳回。检查剖视双轮廓直径的文字也落在两箭头之间。
   - 孔径、螺纹文字必须水平排在折线横段上方。文字放在横段末端之外、斜排在指向孔的斜段上、横段过短或与斜段断开时驳回。检查相邻位置度框格与横段之间的净空。角度弧长够放下文字或方框和箭头时，检查文字位于弧中、沿切线排布。
   - 基准必须使用实心三角形及正交短杆。字框侧角连接、三角形悬空、单面基准对齐尺寸箭头、导出中面或轴线基准错开尺寸箭头均驳回。
   - 框格接线必须短直、水平或竖直，并接在框边正中点。斜线、拐角接线和无关联的框格均驳回。
   - 双箭头尺寸的轴线/中面框格从实际尺寸箭头共线接出，悬在竖直尺寸线侧边时驳回。圆柱度与跳动的表面控制在剖视直径的尺寸界线上着箭，并与尺寸箭头错开至少 4 mm。检查 `frame_station` 和实际 PNG。
4. **`[ZERO_M_AND_CZ]` `0Ⓜ`/`Ⓜ` 与 `CZ` 视觉核验**：
   - 核对 `0Ⓜ` 尺寸的上下极限及其与框格的关联。模型按基本尺寸制造时可显示 `Ø4.2 +0.4/0`，按中差 4.4 mm 建模时应显示 `Ø4.4 ±0.2`，两种标注对应的极限均为 4.2 和 4.6 mm。检查是否重复叠加了 `Ⓔ`。
   - 未完全锁死旋转自由度的成组孔系位置度是否标出了 `CZ`？
   - 轴承室、压装销孔等红线特征是否标出了 `H7 Ⓔ` 且**无** `Ⓜ`？
5. **`[TED_CLOSURE]` TED 理论正确尺寸闭环**：
   - 凡带位置度 `⌖` / 轮廓度 `⌓` 的特征，其 PCD、角度、相位角、X/Y 坐标定位尺寸是否全部带方框 `[ ]`？
   - 边到孔心、孔心到孔心等位置度定位尺寸出现 `±` 或配合代号时驳回。检查控制对应的是被定位的孔，且包含全部 TED。
6. **`[NO_CLOSED_CHAIN]` 无封闭尺寸链与总尺寸齐全**：
   - 同一方向是否存在首尾闭合且未加参考括号 `()` 的封闭尺寸链？
   - 外形总长/总宽/总高（或最大外径/总高）及关键台阶/孔深是否齐全？
7. **`[VIEW_CLEANLINESS]` 视图清洁度**：
   - 内部轴承室、台阶孔、沉头孔是否通过剖视图清晰表达？是否无杂乱内部虚线、无多余相切边？中心线与分度圆线是否完整？
   - 检查每个圆周阵列成员的投影孔心。径向分度圆标记与正交中心标记重复时驳回，独立孔保留各自的中心标记。
8. **`[ISO_22081_NOTES]` 标题栏与 ISO 22081 技术要求**：
   - 58 模板标题栏是否完整未被破坏？
   - 技术要求是否**左对齐**、无乱码方块，且明确写出 `ISO 8015 独立原则` 与 `ISO 22081` 的具体未注面轮廓度及未注线性尺寸值（且无编造的 `ISO 22081-mK`）？

## 审图输出与微调补丁格式（`visual_review.json`）

```json
{
  "overall_passed": false,
  "checklist": {
    "ZERO_COLLISION": "PASS | FAIL",
    "SCALE_AND_BALANCE": "PASS | FAIL",
    "ARROW_SYNTAX": "PASS | FAIL",
    "ZERO_M_AND_CZ": "PASS | FAIL",
    "TED_CLOSURE": "PASS | FAIL",
    "NO_CLOSED_CHAIN": "PASS | FAIL",
    "VIEW_CLEANLINESS": "PASS | FAIL",
    "ISO_22081_NOTES": "PASS | FAIL"
  },
  "scale_adjustment": {
    "need_rescale": false,
    "suggested_scale": null,
    "reason": null
  },
  "layout_patches": [
    {
      "target_id": "G_05",
      "issue": "位置度框格右缘距剖视图轮廓不足 4mm",
      "action": "SHIFT | FLIP_QUADRANT",
      "shift_dx_mm": 0.0,
      "shift_dy_mm": 8.0,
      "new_quadrant": null
    }
  ],
  "engineering_defects": [
    {
      "severity": "ERROR",
      "target_id": "G_03",
      "description": "跳动基准仅引用浅止口 B，缺少主平面基准 A",
      "return_to_stage": 2,
      "negative_case_entry": "短轴止口（L/D < 0.3）不得单独作为跳动第一基准，必须写作 | A | B |"
    }
  ]
}
```

## 闭环决策规则

- 仅存在 `layout_patches` 或 `scale_adjustment` → 回跑 Stage 4 微调重绘（最多 2 轮）。
- 存在 `engineering_defects` → 回退 Stage 2 修改 `drawing_plan.json` → 经 Stage 3 门禁复验 → 重跑 Stage 4，并将新发现错例追加至 [negative_cases.md](../examples/negative_cases.md)。
