# ERP 自动化实测标定与铁律

> 2026-11-16 / 17 实测。屏幕 1920×1080，DPI 125%（进程感知=2）。
> 本文所有坐标与操作序列均经过真机验证，改动前请重新实测。

---

## 一、环境约束（最先看，踩过四次）

### E 盘是 exFAT，写入极不可靠

| 现象 | 说明 |
|---|---|
| SQLite 第二个连接写入 | `attempt to write a readonly database` |
| 普通 json / png / xlsx 覆盖 | `PermissionError: [Errno 13]` |
| `shutil.copy2` 到 E 盘 | 必然失败（内部先删后建） |
| `open(path, 'wb')` | 必然失败（需要截断） |

**唯一可用的覆写方式**：

```python
with open(dst, 'r+b') as f:
    f.seek(0)
    f.write(data)
    f.truncate()
```

**结论**：所有**写入型产物**一律放 NTFS 盘，只在最后同步回 E 盘。

- 数据库：`C:\QuickDiceData`
- 识别输出 / 预检 / 录入数据 / 截图：`C:\QuickDiceOutput`
- 启动识别：`--data-dir C:/QuickDiceData`

### 凭据命名空间绑死 data 路径

`WindowsVault.__init__` 里 `namespace = sha256(str(workspace))[:24]`，
data 目录一换路径，旧 API Key 就读不到（表现为 `missing_key`）。

迁移方法：

```python
from quickdice.vision.credentials import WindowsVault
WindowsVault(旧路径).get('2','gemini')  # 读出
WindowsVault(新路径).put('2','gemini', key)  # 写入
```

---

## 二、识别链路

| 项 | 结论 |
|---|---|
| 模型 | 用 `gemini-2.5-flash`；`gemini-omni-flash-preview` 配额为 0，稳定 `http_429` |
| API Key | 支持 `AQ.` 开头的新版（实测 200 OK） |
| `--limit` | 已修：转为 `--sha` 白名单，不再截断 manifest |
| 失败重试 | 已修：`failed` / `blocked_provider` 会重置为 `pending` 重跑（`in_flight` / `indeterminate` 仍禁止重发） |
| 旧状态锁死 | `latest.json` 指向的 journal 会复用历史失败状态，必要时移走 journal 强制重跑 |

---

## 三、ERP 录入坐标

### 3.1 表头（VAT Purchase Edit Form）

| 字段 | 坐标 |
|---|---|
| Supplier Invoice No | (660, 114) |
| Supplier Code | (660, 114) → 同位置，靠字段切换 |
| Supplier Code 右侧按钮 | ▼ (742,110)｜✏ (769,110)｜**⊕ 新建 (794,110)** |
| Purchase Account / Cost Center | 见 `HEADER_FIELDS` 常量 |

### 3.2 Ledger Account 对话框（新建供应商）

对话框 rect `(459,83)-(1460,938)`，标题 `Create / Edit Ledger Account:`。

**19 个可自动填写字段**（带阿拉伯文标签的框才是阿语字段）：

| 字段 | 坐标 | 填什么 |
|---|---|---|
| Account Head Name（英） | (900,283) | 票面无英文名时填占位 |
| Account Head (In Arabic) | (900,330) | 票面阿语名 |
| Supplier Name（英） | (524,485) | 同上 |
| Supplier Name (Arabic) | (1013,486) | 票面阿语名 |
| Supplier VAT Number | (600,543) | 票面 VAT |
| Supplier Other ID | (1290,545) | CR 号码 |
| Address - Street Name | (523,598) | |
| Address Street (Arabic) | (1013,599) | |
| Additional Address | (523,651) | |
| Additional Address (Arabic) | (1013,651) | |
| Building Number | (523,705) | 4 位数字 |
| Client City | (689,705) | |
| Client City (Arabic) | (1013,705) | |
| Additional Number | (523,759) | 4 位数字 |
| Province / State | (690,759) | |
| Province (Arabic) | (1013,760) | |
| Postal Code | (521,813) | 5 位数字 |
| District / Neighborhood | (688,813) | |
| Neighborhood (Arabic) | **(1250,813)** | 框极窄，且与 Country Code 同行，**必须在 Country Code 之前填** |

**绝不写入**：`Group VAT No (729,543)`

### 3.3 两个必填下拉（LookUpEdit）

```
Other ID Type:  点箭头 (1175,544) → 等 0.5s → 按 c → 回车   → Commercial Registration
Country Code:   点框中间 (1320,822) → 等 0.5s → s → a → 回车 → Saudi Arabia
```

**三条硬规则**：

1. **展开后绝对不能截屏或枚举窗口**——任何多余操作都会立刻关闭下拉
2. **不能用键盘直接打 `SA`**——列表按 Country 名排序，会落到 `Austria`；必须逐字符 `s`、`a`
3. **点框中间比点箭头可靠**——箭头位置容易偏 20~30px

### 3.4 其他按钮

| 位置 | 坐标 |
|---|---|
| Register 的 Add New VAT Purchase Bill | (950, 957) |
| Inventory 的 Paste from Excel | (150, 980) |
| Inventory 的 Upload Items | (277, 980) |
| Attach → Attachments | (88, 938) → (338, 938) |
| Save & Close | (457, 978) |

---

## 四、流程铁律（现场经验，全部验证过）

### 4.1 SlNo 唯一约束冲突 = 商品已上传成功

弹出 `列"SlNo"被约束为是唯一的。值"1"已存在` 说明**该票商品此前已上传**，
残留存在 ERP 暂存表，**退出页面不会清除**。

正确做法：**跳过 Upload，直接进入保存**。
错误做法：关闭 Inventory 重开再粘贴（无效，会死循环）。

### 4.2 上传成功后自动返回，不要点 Back

`Stock List has been Updated to VAT Purchase Voucher Successfully.` 弹出后，
Inventory 会**自动关闭并返回主界面**。此时再点 Back 是多余操作，会打乱后续定位。

### 4.3 输入框必须双击（或单击后停顿）再粘贴

`keys.click` 两次间隔 1.4 秒**不构成双击**。已在 `keys.py` 加 `double_click`
（两次按下间隔 ~70ms）。

表单字段填写用：**单击 + 等 0.35s + ctrl+A + 粘贴**（地址区实测有效）。

### 4.4 录入前锁定英文输入法

`quickdice.erp.input_method.InputGuard` 上下文管理器：进入切 `en-US`（HKL 0x0409），
退出恢复原布局。中文输入法激活时 `ctrl+v` 前的字符可能被拦截成候选词。

### 4.5 每票开始前清场

上一张的 `VAT Purchase Details updated Successfully` 会延迟弹出，
被下一张的 `handle_dialogs` 捕获，干扰表头写入。必要时在 `enter()` 开头加 `drain_dialogs()`。

---

## 五、供应商匹配

### 5.1 匹配优先级

```
1. 名称精确匹配
2. VAT + 名称
3. 名称 token 相似度
```

### 5.2 VAT 是唯一键

`_supplier_by_vat_and_name` 中，**VAT 唯一命中即认定 exact**，
不再用名称否决——阿语票面配英文台账，名称永远对不上。

### 5.3 VAT 命中多条 = ERP 重复建档

按**详情完整度**择优（`erp_entry.pick_complete_supplier`）：

```
填 Supplier Code → 点笔图标 (769,110) → 打开详情页
→ 统计非空输入框数量 → 关闭（不保存）
→ 选字段最多的那个
```

已知重复：`373163127700003` → `L02518` / `L02284`（同一家 Sample Gulf）。

### 5.4 供应商台账

`Reference-Data/<公司>/Suppliers.xlsx`，1820 条（截至 2026-11-17）。
列：`Account Code | Supplier Account/Cash Account | Account Head (Arabic) | SupplierVATNo | RecordStatus`

**新建供应商后需追加一行**，否则下次同一家还会触发新建。

### 5.5 新建供应商的触发条件

票面 `supplier_account` 为空 **且** VAT 未命中台账。

真实发票场景规则：
- **只填票面存在的字段**，票面没有的不要编造
- `Other ID Type` 与 `Country Code` 是**必填**，必须选
- 填完停在 Save 前，人工核对后保存

---

## 六、已知问题与待办

| 问题 | 状态 |
|---|---|
| 供应商下拉列表无法批量读取 | UIA 只有结构无值；Ctrl+A 不全选；Ctrl+C 只能单格；右键会改表单。**改用 xlsx 台账** |
| `Close the application?` 弹窗 | **根因已定位并修复**：`batch_entry.cleanup()` 把 `VAT Purchase Edit Form` 当普通窗口发 WM_CLOSE，ERP 随即弹自绘确认框；该框不是 `#32770`，`drain_dialogs` 永远抓不到 → 阻塞。改法：表单用 Back 退出（700,994），主窗口（标题含 `QuickDice ERP`）永不关闭，未知弹窗按钮不盲点 |
| 附件步骤偶发 `InvalidWindowHandle` | 粘贴后对话框可能已被系统关闭，已加 `IsWindow` 校验 + 回车兜底 |
| GSCode 生成 | 票面无物料编码，需按 Stock Group 在 ERP 内生成，当前留空由 ERP 处理 |
| ~~2026-11 那批测试票的凭证号~~ | **已作废**：用户已于 2026-11-17 删除全部测试票并替换为正式票，`PUR-2026-019778~019782` 不再存在，不要再去 Register 查找 |

---

## 六点五、Register 列表页禁区（用户明确要求）

`VAT Purchase Register` 在本项目里**只允许点 `Add New VAT Purchase Bill (950,957)`**。

禁止：改日期筛选、点 `Show Records`、滚动列表、点行、排序、读列表判断保存或附件。

理由：日期框是 `dd-MM-yyyy` 掩码，程序化输入会把 `19-Oct-2026` 打成 `19-Oct-0026`
（2026-11-17 实测），置空或非法值直接触发 `Error on Retrieving VAT Purchase Register.`（P0-1），
整页数据被清空。核对凭证只能靠"打开表单 + 只读控件"。


---

## 七、性能基线

| 场景 | 耗时 |
|---|---|
| 单张票完整录入（1~3 行明细） | 144~148s |
| 单张票完整录入（9 行明细） | 148.7s |
| 识别 6 张票（Gemini native_pdf） | 约 5~6 分钟 |
| Ledger 对话框加载 | 3~10s（受服务器响应影响） |

网络差时状态栏会显示 `0.01~0.09 Mbps`，此时 Add New 可能 90s 无响应，
**不是代码问题**。
