---
name: quickdice-erp-entry
description: QuickDice 录票链路（识别 → 生成录入数据 → ERP 录入 → 保存）改代码、排查失败、加功能时的作业规程：先定位层、查 HARD-RULES 相关 R-xx、按层验证、实测后补规则。Use when editing or debugging scripts/erp_entry.py, scripts/batch_entry.py, src/quickdice/erp/*, entrydata、fast_* 识别、zatca_qr、ui/erp_entry_page.py，或用户说「这张票录错了」「ERP 报错」「录票失败」「改一下录票/识别/生成」「坐标不对」「供应商建档」「Stock Group / 发号」。Do not use for 手工把发票做成 XLSX 导入表（那是 quickdice-invoice-entry，规则已过时，不用于本项目代码）、拆分或改名 PDF（saudi-erp-invoice-organizer / saudi-erp-vat-invoice-table）、纯界面样式调整。
---

# QuickDice 录票链路作业规程

跟用户说话用简单直白的中文；结论必须标注「实测」或「推断」。

## 目的

本项目的规则都是真机踩坑换来的，散落在 CLAUDE.md、docs/HARD-RULES.md、docs/AI-PHASE-RULES.md 里。
这个 skill 不重复规则本身，只规定**改动的顺序**：先找对层、先读对规则、改完按层验证、实测后把结论写回规则文件。

## 何时用 / 何时不用

用：改录票链路任意一层的代码；排查某张票录入失败或录错；加新的校验或自动化步骤；改坐标、弹窗、等待时间。
不用：手工生成 XLSX 导入表（quickdice-invoice-entry，见下文「相邻 skill」）；拆分或改名发票 PDF（saudi-erp-*）；只改界面颜色、字号、布局。
正反例：[templates/trigger-examples.md](templates/trigger-examples.md)

## 输入

| 字段 | 必填 | 缺了怎么办 |
|---|---|---|
| 要改什么 / 出了什么问题 | 必填 | 追问一句，不猜 |
| 涉及哪张票（票号或 PDF） | 排查时必填 | 问用户；或从 `output/ERP-ENTRY-DATA.json`、最近的 `output/erp-entry-*.log` 里找 |
| 日志原文 / 报错原文 | 排查时可选 | 先自己读最近日志，读不到再问 |

可读：项目全部文件、`output/`、`data/` 下的日志与 JSON。工具：读写代码、跑 pytest、只读命令。

## 步骤

固定步骤（每次都做）：

1. **定层**：判断改动属于 识别 / 生成 / 录票 / 界面 / 工程 哪一层，查 [references/layer-map.md](references/layer-map.md) 得到该层的文件、R-xx 编号、测试命令。跨层的需求拆开，不在一层里补另一层的逻辑（AI-PHASE-RULES §六.3）。
2. **读规则**：按上一步拿到的编号读 docs/HARD-RULES.md 对应条目；涉及模型调用（识别、单位、阿语、二维码以外的任何 AI）再读 docs/AI-PHASE-RULES.md；涉及坐标读 docs/ERP-AUTOMATION-NOTES.md。HARD-RULES 与 CLAUDE.md 冲突时以 HARD-RULES 为准。
3. **列冲突**：动手前写出「本次改动碰到的 R-xx」清单。命中的规则只能**增强**，不能换实现方式；确需替换，先向用户说明理由，等确认。
4. **改代码**，同时守住工程约束：路径走 `paths.py`（R-37），E 盘覆盖写走 `atomic_write_text` / `append_text`（R-36），坐标常量集中放并注明 1920×1080 / DPI 125%（CLAUDE.md §五），中文注释。
5. **按层验证**：跑 layer-map 里该层的测试组，再对照 HARD-RULES §7「改动后的验证清单」做对应项。测试已知坏掉的组（layer-map 里标注）要说明是旧问题还是新问题，不能混在一起说"通过"。
6. **判断是否需要真票**：改了 ERP 操作序列、坐标、等待、弹窗处理 → 必须真票验证（CLAUDE.md §五），状态记 `need_real_run`，把要用户执行的命令原样给出。
7. **沉淀**：真票或真数据实测通过后，在 HARD-RULES 追加新 R-xx（规则 / 为什么含日志原文 / 破坏后现象 + 变更日志一行），并更新 HANDOFF.md 第 3A 节的状态。没实测的只写进 HANDOFF 的「推断 / 待验证」。

判断步骤（需要推理）：定层时的归属判断；某个失败是「票面问题」还是「识别问题」还是「录入问题」（参考 R-48）；排查难缠的偶发问题时，配合 diagnosing-bugs 建可复现的反馈回路。

## 输出

Markdown，第一行固定写状态：

```
status: ok | need_input | need_real_run | failed
层：识别 / 生成 / 录票 / 界面 / 工程
碰到的规则：R-xx, R-yy（只增强 / 已说明替换理由）
改了什么：文件:行 + 一句话
验证：跑了哪些测试（几过几败，哪些是旧问题）；HARD-RULES §7 对应项结果
待用户执行：（need_real_run 时）原样可复制的命令
沉淀：新增 R-xx / 更新 HANDOFF 3A / 无（未实测）
```

## 状态分支

- ok：改动完成，按层测试通过，且不涉及 ERP 操作序列（或已真票通过）。
- need_input：不知道改什么、哪张票、或要替换已实测规则但用户未确认。只问一个短问题。
- need_real_run：代码与离线测试已完成，但必须用户开 ERP 真票验证才能算完成。
- failed：说明卡在哪、试了什么（最多 3 种做法），不猜原因。

## 不做的事

- 不替用户在 ERP 里点保存、改凭证、删凭证。
- 不运行花钱的识别（Gemini 调用）去"试试看"；同一 SHA 不重发（CLAUDE.md §四）。
- 不手工改 `Reference-Data/**/Suppliers.xlsx`、`data/gs-code-state.json`、`data/code-overrides.json`。
- 不重启或关闭用户正在运行的 QuickDice GUI（HANDOFF §9.6）。

## 安全闸门

以下动作执行前必须得到用户在本次对话里的明确同意：

- 运行 `scripts/batch_entry.py` 的任何形式（`--check-only` 除外）。注意 `--no-save` 也会**真实补齐供应商台账**，不是无副作用演练。
- 任何会操作 ERP 窗口的脚本（`erp_entry.py`、`erp_*.py` 探针）。
- 对真实发票发起识别或复验（产生费用）。

永远禁止：对 VAT Purchase Register 列表页做 Add New 以外的任何操作（R-32）；下拉展开后截屏或枚举窗口（R-33）。

## 相邻 skill

- quickdice-invoice-entry（用户本地仓库）：手工把发票做成 XLSX 导入表，是本应用之前的旧流程；其中多条规则已被 HARD-RULES 取代，**不要把它的规则用到本项目代码上**。差异清单见 [references/legacy-skill-diff.md](references/legacy-skill-diff.md)。
- saudi-erp-invoice-organizer / saudi-erp-vat-invoice-table：录票之前的拆分与改名，不改本项目代码。
- diagnosing-bugs：排查难复现的问题时在第 5 步里用它建反馈回路。
- writing-for-agents：修改本 skill 或 HARD-RULES 文字时用。
- code-modernization（插件）：用户说「做个体检」「画模块关系」「挖业务规则」「出改造方案」「拆 erp_entry」等重构类需求时，由 AI 代为调用 `modernize-*` 命令并用中文汇报，用户不打英文命令。对照表与规则见 [references/modernization-cn.md](references/modernization-cn.md)。

失败样本记录：[checklists/bad-case-log.md](checklists/bad-case-log.md)
