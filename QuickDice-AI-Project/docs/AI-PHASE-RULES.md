# AI 阶段规则手册

> 凡是涉及 AI 的环节，动手前先读这一份（CLAUDE.md 顶部有强制引用）。
> 立项依据：2026-11-19 用户要求「凡是涉及 AI 的阶段都需要先读规则文件，看常见问题怎么解决」。
> 硬约束（环境、坐标、ERP 铁律）在 `CLAUDE.md`；本文件只补 AI 相关的做法与踩坑。

---

## 一、哪些环节算 AI 阶段

| 环节 | 代码位置 | 花钱 | 失败是否阻断 | 备注 |
|---|---|---|---|---|
| PDF 识别 | `vision/gemini.py`、`fast_live.py` | 是，按图计费 | 阻断该票 | `gemini-2.5-flash`；`omniflash` 配额 0 会稳定 429 |
| 单位推断 | `erp/units.py` | 是，小 prompt | 不阻断 | 票面没写单位才调 |
| 阿语补全 | `erp/arabic.py` | 词典未命中才调 | 不阻断 | 只翻译「英文有值、阿语为空」的字段 |
| 日期兜底 | `erp/payload._ai_parse_date` | 是，40 token | 不阻断（失败仍按「无法识别日期」） | 内置格式全失败才调，只规整不推断（R-83） |
| 页签定位兜底 | `erp_entry.select_form_tab` | 否（当前纯坐标） | 不阻断 | **未接 AI**，见 §3.4 |
| 明细描述比对 | `erp_entry.compare_lines` | 否（本地 difflib） | 见 §四 | 相似度阈值 0.75 |

判断标准：只要一次运行会**发出网络模型调用**，就按本文件执行。

---

## 二、输入输出契约

### 2.1 识别
- 输入：PDF 文件（原件，不裁剪）
- 输出：`*.extraction.json`，结构见 `fast_ai.NESTED`
- **票面事实是权威**：AI 只负责「读出来」，不许推断、不许补齐、不许改数字
- 任何补全（单位、阿语）在**生成阶段**做，不能回写识别结果

### 2.2 阿语补全
- 只在 `supplier_details` 里「英文有值 + 阿语为空」时触发
- 内置词典优先（Riyadh / Jeddah / Dammam… 见 `arabic.CITY_DICT`、`PROVINCE_DICT`）
- 模型返回必须是阿拉伯字符（正则 `[\u0600-\u06FF]`），否则**留空并记缺口**
- 绝不写乱码、绝不音译英文充数

### 2.3 单位推断
- 票面 `unit` 为空才调；命中常用词直接给结果
- 推断失败只记日志，不阻断生成

---

## 三、常见问题与处置

### 3.1 「描述被物料主档替换」/「明细行丢空」
**现象**：上传成功，但凭证里 Code 或 Description 某行变成空白，或描述与票面不一致（相似度 0.57~0.67）。

**原因**：ERP 命中已存在的 Code 时，会用物料主档的描述覆盖票面描述，冲突严重时整行内容丢空。

**处置**（2026-11-19 用户定的规则）：
1. 上传后明细空白 → 重新上传
2. Code 或 Description 不一致 → 给**冲突的那几行**换「微扰 Code」：只插 `.`、空格、`ˊ`、`ˋ` 之类几乎看不见的符号，**数字一个不动**
   - 例：`MTRL-04425` → `.MTRL-04425` / `MTRL.-04425` / `MTRL -04425` / `M.TRL-04425`
   - 实现：`erp_entry.duplicate_code(code, attempt=n)`
3. 最多 3 轮
4. 3 轮仍失败（Code 项失败 / Description 不一致 / 上传后空白）→ **跳过该票**，不卡整批：
   - 源 PDF 改名加备注：`2026-11-19=152063.pdf` → `2026-11-19=152063（明细无法上传）.pdf`
   - 抛 `SkipInvoice`，批次继续下一张
   - **注意：预分配凭证号已消耗，ERP 不会自动取消**，下一票开始前必须重新读号

### 3.2 「上传后明细空白」
按 3.1 第 1 条重传。重传即覆盖（ERP 的 Upload 是覆盖凭证现有明细，不是追加），
不需要先清空凭证明细。

### 3.3 「明细读不到」
UIA 在远程 ERP 上会超时（`erp_lines_probe.py` 35s 上限）。**读不到不等于失败**，
以 ERP 的 `Stock List has been Updated to VAT Purchase Voucher Successfully.` 为准，记 warn 继续。

### 3.4 「页签切不过去」
- 页签是 DevExpress 自绘，UIA 枚举一次要 **120s**（跨 Radmin 的逐次 RPC），不能用在热路径
- 坐标点 (249,51) 有效；**不要用 (254,55)**，那是页签与内容区的分界线，点击会被 TabPage 吃掉
- 点完必须验证：看「生效日期」输入框 (45,104)-(299,124) 是否可见
- 失败重试 3 次仍不行的处理：本票失败（不能带着错误页继续填，否则日期会写进主页面）
- **AI 兜底未实现**：如需加，做法是截页签区域（700×90）问模型目标页签中心 x，单次约 2~5s；
  收益有限（坐标法实测第 2 次就成功），加之前先确认坐标是否真的漂移

### 3.5 「卡顿 / 超时」
先排网络，再怀疑 ERP（2026-11-19 用户定的顺序）：
1. 本地网络：`ensure_network()` 实测 Q 盘可写性
2. 本地正常 → 看 Radmin VPN 是不是断连；入口路径**自扫描**（公共桌面 → 用户桌面 → 开始菜单 → 安装目录），
   不同机器路径不同，不能写死
3. 都不行才当成 ERP 卡死，按 §四 降级

### 3.6 「凭证号不能当保存成功证据」
ERP 打开表单时就预分配了凭证号，保存前后不变。**唯一判据是表单窗口持续消失**
（连续 6 次、约 2s 查不到）。保存期间 ERP 会临时隐藏窗口，看一眼就判成功会导致
后续 cleanup 用 Back 把没保存的票丢掉（2026-11-19 踩过）。

---

## 四、重试与降级

| 场景 | 重试上限 | 用尽后 |
|---|---|---|
| 明细校验（空白 / 冲突） | 3 轮 | 跳过该票 + PDF 改名 + 记账号消耗 |
| 页签切换 | 3 次坐标点击 | 本票失败（不降级到错误页） |
| 打开 Edit Form（.NET 异常） | 3 次重开 | 本票失败 |
| 供应商台账 Update/Close | 不重试，窗口不关直接失败 | 本票失败（防止后续坐标错位） |
| 保存等待表单关闭 | 480s | 记 `SAVE_UNCERTAIN`，批处理暂停等人工核对 |
| 识别调用 | 1 次（同 SHA 不重发，防重复扣费） | 记 `failed`，下次可重试；`in_flight`/`indeterminate` 禁止重发 |

**跳过 vs 暂停**：单票问题用 `SkipInvoice`（继续下一张）；需要人判断的用 `NeedsHumanReview`（整批暂停）。

---

## 五、成本与时长基线（2026-11-19 实测）

| 动作 | 耗时 | 备注 |
|---|---|---|
| 单票识别（Gemini native_pdf） | 10~40s | 取决于页数与网络 |
| 阿语补全（整批 11 张） | < 30s | 词典命中多时几乎不调模型 |
| 打开 Edit Form | 30~47s | Radmin + DevExpress，网络慢时更久 |
| 供应商台账核对（无需补齐） | 2~6s | 含打开、读值、关闭 |
| 供应商台账补齐（补 3 字段） | 15~25s | 含 hover + Update + 等关闭 |
| 明细上传 | 6~8s | 4 行 |
| 保存凭证 | 30~385s | 波动极大，给足 480s |
| **单票全流程** | **190~770s** | 2026-00180 实测 771s |

---

## 六、改动前必做

1. 读 `CLAUDE.md`（环境铁律、ERP 禁区、坐标基线）
2. 读本文件（AI 环节的坑）
3. 确认改的是**哪一层**：识别 / 生成 / 录入，不要跨层补逻辑
4. 坐标类改动必须真机验证，`--no-save` 演练不算验收
5. 改完跑分组测试（全量 25 分钟且互相污染）：
   ```bash
   PYTHONPATH=src python -m pytest tests/test_ui.py tests/test_modern_ui.py --basetemp=.work-tmp/pytest-a -q
   PYTHONPATH=src python -m pytest tests/test_erp_payload_preflight.py tests/test_stock_group_crud.py --basetemp=.work-tmp/pytest-b -q
   PYTHONPATH=src python -m pytest tests/test_storage_scanner.py tests/test_phase2ba3_fast_live.py --basetemp=.work-tmp/pytest-c -q
   ```
   （`C:/QuickDiceOutput` 已废弃，R-37；`.work-tmp/` 在 .gitignore 里。各层完整测试组见
   `.claude/skills/quickdice-erp-entry/references/layer-map.md`）
6. 提交前 `rm -f .git/COMMIT_EDITMSG`（E 盘 exFAT 覆盖写限制）

---

## 七、给应用内 AI 调用的精简上下文

`src/quickdice/erp/ai_rules.py` 里的 `RULES_CONTEXT` 是本文件的精简版，
会被拼进 `arabic.py` / `units.py` 的 system prompt。改本文件的原则性内容时同步更新它，
避免「文档写一套、模型看到另一套」。
