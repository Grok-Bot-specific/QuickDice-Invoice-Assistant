# 旧 skill「quickdice-invoice-entry」与本项目现行规则的差异

> 旧 skill 位置：`E:\Skill - 仓库\quickdice-invoice-entry\`（2026-11-18，手工把发票做成 XLSX 导入表）。
> 本应用是它的自动化继任者。2026-11-22 逐条核对 `SKILL.md` 与 `references/business-rules.md` 后得出本表。
> 用法：改本项目代码时**以右列为准**；左列只在用户明确要求"按旧做法"时参考。

## 一、冲突项（旧做法不能用于本项目）

| # | 主题 | 旧 skill | 本项目现行（依据） |
|---|---|---|---|
| 1 | 凭证号 | 自己按项目文件夹顺序分配 `PUR-2026-XXXXXX` 连续号 | ERP 打开表单时**预分配**凭证号，程序不编号；凭证号也不能当保存成功的证据（CLAUDE.md §3.5、R-22） |
| 2 | Stock Group | 六组之一，**一票一组** | 按明细行推断（`entrydata._stock_group`：RNTL→Rental Services，PROJ / 按小时计→Services）；启用组直接选，禁用组换成替代组再发号（R-49）；`Goods` 在 ERP 不可用，统一走 `Material`（`erp_entry.GROUP_ALIAS`） |
| 3 | Code 判定 | 票面码 → 台账里描述一致就复用 → 按整票组发新号 | 票面码有值就原样用（启用组、禁用组都一样）；只有禁用组且票面码为空时才按起始编号发号（R-49、R-07）；人工覆盖表优先级最高（R-08）；同一张票重复生成复用上次的号（R-09）。**不按描述去复用台账里的码** |
| 4 | 供应商匹配顺序 | 名称归一化全等优先，其次 VAT | **VAT 优先**，VAT 唯一命中就判老供应商，名称不能否决（R-11、CLAUDE.md §3.4） |
| 5 | 未匹配的供应商 | Supplier Code 留空，列出候选，让客户自己去建档 | 程序在 ERP 里**自动新建供应商**，只填票面上有的字段，建完追加进 Suppliers.xlsx（CLAUDE.md §3.3、R-35） |
| 6 | 阿语缺口 | **硬门禁**：缺一处就停下，不出表 | 不阻断：模型没给出合格阿语就留空，并在 `arabic_missing` 里记下缺口（AI-PHASE-RULES §2.2），保持全自动 |
| 7 | 日期 | Voucher Date 一律等于发票日期 | 跨月规则：发票月份与申报月份不同时，Voucher / Supply 用申报月 1 日（R-10） |
| 8 | 地址数字字段 | 票面有就填 | 楼号 4 位、附加号 4 位、邮编 5 位，位数不对就留空（R-39） |
| 9 | 产物 | 单 Sheet XLSX，一票一块堆叠，复刻样式母版 | `output/ERP-ENTRY-DATA.json` + ERP 里直接录入；Excel 只是 Inventory 粘贴的中间格式 |
| 10 | 开工前问 3 个问题 | 每次开工先问，问到 95% 把握 | 全链路自动，不允许人工介入（CLAUDE.md §一）；配置在应用的「发票编码规则」等界面里一次配好 |

## 二、一致项（两边相同，可互相印证）

- 金额不闭合时把单价小数位放大到最多 6 位反算；**永远不为对账去改票面数字**（`entrydata.reconcile_amounts`）。
- Description 只能是纯英文，单行（R-01、R-02）。
- 发票号原样保留 `#`、`/`、`-` 等符号，不清洗。
- Other ID Type 填商业登记（CR / Commercial Registration），Country Code 填沙特（CLAUDE.md §3.2）。
- 录入后 PDF 改名格式 `PUR-2026-XXXXXX=MMDD=发票号.pdf`（2026-11-22 在桌面发票目录实测，与旧 skill 一致）。

## 三、旧 skill 里本项目还没有、值得借鉴的知识（均为**推断**，采用前须用户确认）

| # | 知识点 | 旧 skill 的说法 | 本项目现状（2026-11-22 核对代码） |
|---|---|---|---|
| A | 采购科目分类 | 材料→L00297，设备租赁→L00295，施工 / 检测 / 现场支持→L00292，**纯劳务→L07258，住宿临时设施→L07585** | `entrydata.GROUP_ACCOUNTS` 只有三类（materials / rental / support services），没有劳务和住宿两类 |
| B | 整单折扣 | 明细合计与计税金额的差额应恰好等于折扣额，单独列出，不造负数行 | 现行识别路径（fast_prompt / entrydata / payload）**完全没有折扣处理**；有折扣的票会触发金额反算或误报 |
| C | 阿语单位词典 | حبة→PCS、علبة→Box、كرتون→CTN、لوح→Sheet、جالون→Gallon、برميل→Barrel | `erp/units.py` 全靠模型推断，没有本地词典；词典命中可以省掉一次模型调用 |
| D | 地址解析经验 | 页脚 `Riyadh - Diriyah 11577 - P.O.Box 70558` 的拆法；多分支取与 VAT / CR 对应的总部 | 识别 prompt 里没有这些例子 |
| E | 台账 VAT 重复 | 实测 62 组 VAT 重复（项目账户借用供应商税号） | CLAUDE.md §3.4 只记了 1 组已知重复；多条命中时选字段最全的（`pick_complete_supplier`） |
