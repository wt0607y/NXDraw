# 多模态视觉审图清单与微调指令规范（Stage 4 闭环）

在 Stage 4 导出纯白底单色审图 PNG 后，Agent 直接调用 `read_file` 查看候选图纸 PNG（若有同族黄金样板图 `ref.png` 则一并读取对比），逐项核查以下 **8 项必检清单**，严禁仅凭口头印象放行。

## 8 项必检清单

1. **`[ZERO_COLLISION]` 零碰撞与留白**：
   - 是否存在尺寸文字压线、公差框格互压、基准符号重叠、标注侵入实体内部或剖面线区域？
   - 所有视图和标注是否与 A3 图框、右下角**58 模板标题栏**、技术要求区保持 `>= 8~10 mm` 净空？
2. **`[SCALE_AND_BALANCE]` A3 比例与构图**：
   - 自动选用的比例是否适中（图面不过小留白过多，也不过大拥挤）？
   - 视图间对齐关系（主视/剖视/俯视第一角投影对齐）是否正确？
3. **`[ARROW_SYNTAX]` ISO 1101 附着语法与箭头规范**：
   - 所有线性尺寸是否为**常规居中直尺寸**（无不必要的窄尺寸斜折线）？
   - 所有基准符号（A/B/C）是否使用**实心基准三角形**且引线**短、严格水平或竖直**（无斜穿图面）？
   - 表面类 GD&T 框格是否使用**实心箭头**且引线**短、水平或竖直**？
   - 孔类 GD&T 框格是否**紧贴叠放在对应孔标注正下方**（无多余长引线交叉）？
4. **`[ZERO_M_AND_CZ]` `0Ⓜ`/`Ⓜ` 与 `CZ` 视觉核验**：
   - 标注 `0Ⓜ` 的孔径/外径是否呈现放宽后的明显单向公差带（如 `+0.4/0`），且**未**重复叠加 `Ⓔ`？
   - 未完全锁死旋转自由度的成组孔系位置度是否标出了 `CZ`？
   - 轴承室、压装销孔等红线特征是否标出了 `H7 Ⓔ` 且**无** `Ⓜ`？
5. **`[TED_CLOSURE]` TED 理论正确尺寸闭环**：
   - 凡带位置度 `⌖` / 轮廓度 `⌓` 的特征，其 PCD、角度、相位角、X/Y 坐标定位尺寸是否全部带方框 `[ ]`？
6. **`[NO_CLOSED_CHAIN]` 无封闭尺寸链与总尺寸齐全**：
   - 同一方向是否存在首尾闭合且未加参考括号 `()` 的封闭尺寸链？
   - 外形总长/总宽/总高（或最大外径/总高）及关键台阶/孔深是否齐全？
7. **`[VIEW_CLEANLINESS]` 视图清洁度**：
   - 内部轴承室、台阶孔、沉头孔是否通过剖视图清晰表达？是否无杂乱内部虚线、无多余相切边？中心线与分度圆线是否完整？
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
