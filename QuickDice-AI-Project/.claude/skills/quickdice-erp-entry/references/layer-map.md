# 分层地图：文件 → 规则 → 测试

> 规则条文只在 `docs/HARD-RULES.md`，这里只给编号。编号或文件变了就改这张表。
> 测试基线为 2026-11-22 在 master `ade52db` 上实测。基线变了（修好或新坏）要同步更新。
> 测试命令统一写法（在项目根执行）：
> `.venv\Scripts\python.exe -m pytest <文件…> -q -p no:cacheprovider --basetemp=.work-tmp\pytest-<层>`
> （需要 `PYTHONPATH=src`；`.work-tmp/` 已在 .gitignore 里；不要再用已废弃的 `C:\QuickDiceOutput`）

## 1. 识别层（PDF → extraction.json，花钱）

| 文件 | 作用 |
|---|---|
| `src/quickdice/fast_prompt.py` | 识别 prompt（描述规则、买卖方、供应商英文名） |
| `src/quickdice/fast_ai.py` | 请求组装、缓存键、响应校验 |
| `src/quickdice/fast_live.py` | 实际调用、响应缓存写盘 |
| `src/quickdice/fast_batch.py` | 批次执行、长票跳过、二次复验 |
| `src/quickdice/recognition_ledger.py` | 已识别 SHA 台账 |
| `src/quickdice/vision/gemini.py` | Gemini 客户端 |

规则：R-01 R-02 R-03 R-04 R-05 R-06 R-38 R-40 R-43 R-44 R-45 R-48；另读 AI-PHASE-RULES 全文、CLAUDE.md §四。
测试：`tests/test_phase2ba3_fast_live.py tests/test_phase2ba3_fast_ai.py tests/test_phase2ba3_official.py tests/test_phase2ba3_recheck.py tests/test_phase2ba4_seven.py tests/test_phase2ba4_batch.py`
基线：31 过 / **4 败（已知）**——`test_phase2ba4_batch` 的 progress 回调已改成 3 个参数，测试仍是 2 个参数。
真数据验证：只用已缓存的 extraction.json 复跑，不发新请求；要重新识别须用户同意（花钱）。

## 2. 生成层（extraction.json → output/ERP-ENTRY-DATA.json）

| 文件 | 作用 |
|---|---|
| `src/quickdice/erp/entrydata.py` | `build()` 主流程：分组、发号、科目、成本中心、日期、金额反算、二维码核对 |
| `src/quickdice/erp/payload.py` | `parse_date`、`_supplier_details`（地址位数过滤） |
| `src/quickdice/erp/models.py` | `decimal_text` 数字清洗 |
| `src/quickdice/references.py` | 台账加载、`best_match` 供应商匹配 |
| `src/quickdice/zatca_qr.py` | ZATCA 二维码交叉核对 |
| `src/quickdice/erp/arabic.py` / `units.py` | 阿语补全、单位推断（AI，不阻断） |
| `scripts/build_entrydata.py` | 命令行重建录入数据 |

规则：R-07 R-08 R-09 R-10 R-11 R-12 R-39 R-46 R-49 R-50；阿语 / 单位另读 AI-PHASE-RULES §2.2 §2.3。
测试：`tests/test_erp_payload_preflight.py tests/test_erp_inventory_tsv.py tests/test_erp_date_formats.py tests/test_erp_batch_loader.py tests/test_erp_stock_rules_apply.py tests/test_erp_stock_groups.py tests/test_zatca_qr.py tests/test_excel_references.py`
基线：53 全过。
真数据验证：`build(..., out_path=<临时目录>, infer_units=False, infer_arabic=False, qr_cache_path=<临时目录>)` 对当前 extraction.json 复跑，**不要覆盖** `output/ERP-ENTRY-DATA.json`；对比新旧字段差异。Code 发号改动要连跑两次确认幂等（HARD-RULES §7）。

## 3. 录票层（ERP-ENTRY-DATA.json → ERP 凭证，操作正式账套）

| 文件 | 关键函数（行号以文件为准） |
|---|---|
| `scripts/erp_entry.py` | `enter`、`fill_header_dates` / `verify_header_dates`、`select_form_tab`、`sync_supplier_fields`、`create_supplier`、`append_reference_supplier`、`read_lines_by_ai`、`compare_lines`、`delete_all_line_items`、`duplicate_code`、`drain_dialogs` |
| `scripts/batch_entry.py` | 批量驱动、账套核验、`cleanup`、`--check-only` / `--no-save` |
| `scripts/keys.py` | 激活窗口、点击、按键（前台锁处理） |
| `scripts/erp_lines_probe.py` | 明细读取独立进程 |
| `src/quickdice/erp/input_method.py` | 锁英文输入法 |

规则：R-14 ~ R-26、R-32 ~ R-35、R-41 R-42 R-47；CLAUDE.md §三 全部；坐标见 docs/ERP-AUTOMATION-NOTES.md。
测试（离线，只能证明没写坏语法与契约）：`tests/test_erp_uia_fake.py tests/test_fake_inventory_paste.py tests/test_erp_win_gui.py tests/test_erp_service.py tests/test_erp_readback_contract.py tests/test_erp_fake_window.py`
基线：22 过 / 2 跳过。
**离线测试通过 ≠ 完成**：改了操作序列、坐标、等待、弹窗处理，必须真票验证 → 状态 `need_real_run`，给用户这三条命令（ERP 已开并停在 Register 页）：

```powershell
.venv\Scripts\python.exe scripts\batch_entry.py --check-only
.venv\Scripts\python.exe scripts\batch_entry.py --invoices <票号> --no-save
.venv\Scripts\python.exe scripts\batch_entry.py --invoices <票号>
```

注意第二条也会真实补齐供应商台账。日志看 `output/erp-entry-*.log`，判据对照 HARD-RULES §7。

## 4. 界面层（PySide6）

| 文件 | 作用 |
|---|---|
| `src/quickdice/ui/erp_entry_page.py` | ERP 录入页、再次识别、录入进度 |
| `src/quickdice/ui/float_bar.py` | 悬浮条（暂停 / 终止） |
| `src/quickdice/ui/alerts.py` | 告警中心 |
| `src/quickdice/ui/drawers.py` | 单票核对等抽屉 |
| `src/quickdice/ui/window.py` / `pages.py` | 主窗口、页面组装、快捷键 |

规则：R-04 R-13 R-27 R-28 R-29 R-30 R-31。
测试：`tests/test_ui.py tests/test_modern_ui.py tests/test_stock_group_crud.py`
基线：**进程崩溃（已知，旧问题）**——`window.py` `resizeEvent` 访问已释放的页面控件，access violation；在 da9eb20 上同样会崩。修好前界面改动只能靠用户启动 GUI 肉眼验证（AI 自己启动的 GUI 约 3 秒会被回收，见 HANDOFF §3）。

## 5. 工程层（跨层约束）

| 主题 | 规则 / 位置 |
|---|---|
| 路径 | R-37，`src/quickdice/paths.py`；`src` 内仍有约 19 处硬编码 `E:/QuickDice-AI-Project`，新代码不要再加 |
| E 盘写入 | R-36，`paths.atomic_write_text` / `paths.append_text`；`git commit` 前删 `.git/COMMIT_EDITMSG` |
| 凭据 | CLAUDE.md §二：WindowsVault namespace 由 data 路径 sha256 决定，改路径会读不到 Key |
| 坐标常量 | CLAUDE.md §五：集中放置，注明 1920×1080 / DPI 125% |
| 一次性脚本 | CLAUDE.md §五：不往 `scripts/` 堆 `_*.py` 探针；临时脚本放会话临时目录 |
| 类型检查 | 根目录 `pyrightconfig.json` 指向 `.venv`；Qt / pywinauto 存根噪音多，重点看 `reportUndefinedVariable`、`reportCallIssue`、对自家对象的 `reportAttributeAccessIssue` |
| 拦截规则 | 规则写在 `.claude/hookify.*.local.md`（三条：硬编码路径 R-37、E 盘覆盖写 R-36、改 ERP 链路提醒），**纯 ASCII**（hookify 用 GBK 读，含中文会被静默丢弃）。送达方式两路：hookify 的 warn 只是 `systemMessage`，**只给用户看**；让 AI 真正收到的是 `.claude/hooks/rule_context.py`（PreToolUse `additionalContext`，UTF-8 读同一批规则，只提醒不拦截，出错静默放行），由本机 `.claude/settings.local.json` 以 exec 形式用真实 `python.exe` 调用（避开 `python3` 别名偶发失败）。hookify 的 `bash` 事件对 PowerShell 工具无效，命令类闸门靠本 skill 的「安全闸门」一节 |
