# QuickDice AI Auto Invoice — 项目操作铁律

> **动手改代码前，先读 [docs/HARD-RULES.md](docs/HARD-RULES.md)** —— 那里是全部
> 「已真机实测通过」的功能与顺序，标为不可破坏；改之前先搜一遍，改之后按它的验证清单跑。
> 本文件是原则性铁律，HARD-RULES 是可执行的实现级规则，两者冲突以 HARD-RULES 为准。
>
> 坐标细节见 [docs/ERP-AUTOMATION-NOTES.md](docs/ERP-AUTOMATION-NOTES.md)。
> 所有条目均为 2026-11-16/17 真机实测结论，改动前必须重新实测验证。
>
> **维护约定：每次真机实测通过一项功能，立即在 HARD-RULES.md 追加一条 R-xx**，
> 写清「规则 / 为什么（含日志原文）/ 破坏后的现象」。这是本项目唯一允许持续变长的文件。
>
> **涉及 AI 的环节（识别 / 单位推断 / 阿语补全 / 任何模型调用）动手前必须先读
> [docs/AI-PHASE-RULES.md](docs/AI-PHASE-RULES.md)** —— 那里有 AI 阶段的契约、
> 常见问题处置和重试上限；精简版上下文在 `src/quickdice/erp/ai_rules.py`。

## 一、目标：全自动，不允许人工介入

用户明确要求：PDF 识别 → 预检 → 数据生成 → ERP 录入 → 保存，**全链路自动跑通**。
出现需要人工点击、人工确认才能继续的情况，视为链路缺陷，要修掉，而不是让人顶上。

## 二、环境铁律

| 项 | 约束 |
|---|---|
| E 盘文件系统 | **exFAT，写入不可靠**。SQLite 报 `attempt to write a readonly database`；json/png/xlsx 覆盖报 `PermissionError` |
| 数据库位置 | `C:\QuickDice ERP\QuickDice ERP Solutions\QuickDice-AI-Project\data`，启动带 `--data-dir "C:/QuickDice ERP/QuickDice ERP Solutions/QuickDice-AI-Project/data"`（R-37；`C:\QuickDiceData` 已废弃）。写入走 `paths.atomic_write_text` / `append_text`（R-36） |
| 产物位置 | 录入数据/日志/截图 → `C:\QuickDice ERP\QuickDice ERP Solutions\QuickDice-AI-Project\output`；识别产物 → `C:\QuickDice ERP\QuickDiceOutput`（R-37；`C:\QuickDiceOutput` 已废弃）。代码里一律取 `paths.DATA_DIR / OUTPUT_DIR / EXTRACTION_DIR` |
| 凭据 | `WindowsVault` 的 namespace 由 data 路径 sha256 决定，**换路径就读不到 API Key**；迁移需从旧 namespace 读出再写到新 namespace |
| 模型 | 识别用 `gemini-2.5-flash`；`gemini-omni-flash-preview` 配额为 0 会稳定 429 |

## 三、ERP 录入铁律（每条都踩过坑）

### 3.0 Register 列表页：只点一个按钮，其余一律不碰
`VAT Purchase Register` 页面在本项目里**只有一个合法操作**：

```
Add New VAT Purchase Bill → (950, 957)
```

**禁止**在该页面做以下任何事（用户明确要求，2026-11-17）：

- 改日期筛选框 / 点 `Show Records`
- 滚动列表、点击表格行、排序、右键
- 读列表内容来判断"票是否已保存""附件是否已上传"

原因：日期框是 `dd-MM-yyyy` 掩码，程序化输入极易写坏（实测打成 `19-Oct-0026`），
一旦置空或非法就直接触发 `Error on Retrieving VAT Purchase Register.`（P0-1），
把整页数据打空。**这一页对自动化是禁区，不是可选项。**

需要核对某张票时，走"打开该票的表单、只读表单控件"的方式，不要退回去读列表。

### 3.1 表头与明细

1. **SlNo 唯一约束冲突 = 商品此前已上传成功**。正确做法：**跳过 Upload，直接保存**。关掉 Inventory 重开再粘贴无效，会死循环。
2. **Upload 成功后 Inventory 会自动关闭并返回主界面**，不要再点 Back（会打乱后续定位）。
3. **输入框必须双击或用"单击 + 停顿 0.35s + Ctrl+A + 粘贴"**。两次点击间隔 1.4s 不构成双击（`keys.double_click` 内部间隔约 70ms）。
4. **每票开始前清场**：上一张的 `VAT Purchase Details updated Successfully` 会延迟弹出，被下一张误捕获，必要时先 `drain_dialogs()`。
5. **录入前锁定英文输入法**：`quickdice.erp.input_method.InputGuard`（切 en-US，退出恢复）。中文输入法会把 `ctrl+v` 前的字符吃成候选词。
6. 发票号含 `/` 等特殊字符本身不是问题，问题是没双击、没等字段加载完。

### 3.2 下拉框（DevExpress LookUpEdit）

```
Other ID Type:  点箭头 (1175,544)   → 等 0.5s → 按 c → 回车  → Commercial Registration
Country Code:   点框中间 (1320,822) → 等 0.5s → s → a → 回车 → Saudi Arabia
```

- **展开后绝对不能截屏或枚举窗口**——任何多余操作立刻关闭下拉。
- **不能直接打 `SA`**——列表按国家名排序，会落到 Austria；必须逐字符 `s`、`a`。
- 点框中间比点箭头可靠（箭头位置易偏 20~30px）。

### 3.3 新供应商建档（Ledger Account）

触发条件：票面 `supplier_account` 为空 **且** VAT 未命中台账。

- **只填票面存在的字段**，票面没有的不许编造。
- **`Other ID Type` 与 `Country Code` 是必填**，必须选。
- **`Group VAT No` (729,543) 绝不写入**。
- `Postal Code` 按 **5 位**。
- 带阿拉伯文标签的框才是阿语字段：`Account Head Name (EN)` 填英文，`A` 字标头那个才是阿语框。
- `Neighborhood (Arabic)` (1250,813) 框极窄且与 Country Code 同行，**必须在 Country Code 之前填**。
- 供应商代码只有 **L 开头**（不存在 0 开头）。
- 建档完成后**必须往 `Reference-Data/<公司>/Suppliers.xlsx` 追加一行**，否则下次同一家还会重复新建。

### 3.4 供应商匹配

```
1. 名称精确匹配
2. VAT + 名称
3. 名称 token 相似度
```

- **VAT 是唯一键**：VAT 唯一命中即判定 `exact`，不再用名称否决（阿语票面配英文台账，名称永远对不上）。
- **VAT 命中多条 = ERP 重复建档**：填 Code → 点笔图标 (769,110) 开详情页 → 统计非空字段数 → 选最齐全的（`erp_entry.pick_complete_supplier`）。
- 已知重复：`373163127700003` → `L02518` / `L02284`（同一家 Sample Gulf）。

### 3.5 时序与现场（2026-11-17 大批实测补充）

- **前台锁**：从 GUI 里拉起批处理时 QuickDice 窗口占前台，`SetForegroundWindow` 会被静默拒绝，
  坐标点击落到本程序上（表现为"点了 Add New 没反应"）。`keys.activate` 已改为「置顶+AttachThreadInput+校验重试」，
  仍失败就用**真实点击标题栏**解除前台锁；`erp_entry.activate` 失败直接抛错，不静默点错窗口。
- **慢网络必须轮询等待**：这张网 0.01 Mbps，打开表单 10~41s、保存关窗 30~350s。
  上传成功框、Print/Attach 菜单都要轮询（`wait_dialog` 60s、`open_menu` 6s），一次性扫描必定误判。
- **保存成功判据 = 表单窗口消失**，给足 300s；凭证号是预分配的，不能当保存证据。
- **Stock Group `Goods` 不可用**：上传无响应、明细不进凭证，统一按 `Material`（`GROUP_ALIAS`）。
- **Inventory 暂存表不能删行**：该页没有删除按钮，Ctrl+A+Delete 无效，程序化清不空。
  上传成功后 ERP 自动清空；中途失败会残留，残留时下次粘贴报 `SlNo` 唯一冲突。
  **遇到该冲突不要跳过 Upload**（凭证会是空的），照常上传，再用表单明细行数比对票面行数。
- **失败即清场**：`batch_entry` 在每张失败后立即 `cleanup()`，残留表单/弹窗会毒化下一张。


## 四、识别链路铁律

- `--limit` 已改为转 `--sha` 白名单，不截断 manifest。
- **失败状态必须可重试**：`failed` / `blocked_provider` 会被重置为 `pending` 重跑；`in_flight` / `indeterminate` 仍禁止重发（防重复扣费）。
- `latest.json` 指向的 journal 会复用历史状态，必要时移走 journal 强制重跑。

## 五、工程约定

- 中文注释、中文文档；结论必须标注"实测"还是"推断"。
- 坐标类常量集中放置并注明分辨率（1920×1080，DPI 125%），不散落在逻辑里。
- 改 ERP 操作序列后，必须跑一张真票验证，不能只跑 dry-run。
- `scripts/` 下的 `_*.py` 是一次性探针脚本（已归档进 git 历史后从工作区移除），不要再往里堆临时脚本。
- 提交前确认 `.gitignore` 已覆盖 `.work-tmp/`、`outputs/`、`data/`、`__pycache__/` 等产物目录。

## 六、已知未解问题

| 问题 | 状态 |
|---|---|
| ~~W#GU007973 缺 PUR-2026-019780~~ | **已作废**：2026-11-17 用户在 ERP 中删除全部测试票并替换为正式票，`PUR-2026-019778/19779/19780/19781/19782` 均不再存在，不要再去找 |
| ~~000096 的 PDF 附件~~ | 同上，测试票已删除，附件问题随票作废；后续以正式票为准 |
| `Close the application?` 自绘弹窗阻塞 | **已定位并修复**：`batch_entry.cleanup()` 对 `VAT Purchase Edit Form` 发 WM_CLOSE 触发该弹窗，而它非 `#32770`（`drain_dialogs` 抓不到）→ 改为点 Back 退出；主窗口（标题含 `QuickDice ERP`）永不关闭；未知弹窗不盲点第一个按钮 |
| 供应商下拉无法批量读取（UIA 只有结构） | 改用 xlsx 台账，1820 条 |
