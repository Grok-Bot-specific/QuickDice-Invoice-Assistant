你是一名资深 Python Windows 桌面应用开发工程师和自动化系统架构师。
我要开发一款专门用于 QuickDice ERP Windows 桌面软件的 AI 采购发票自动录入工具。
用户人工打开 QuickDice ERP，进入 VAT Purchase Register 或 VAT Purchase Edit Form 页面，并提供采购发票文件夹及本地参考资料。
软件负责：
1. 扫描文件夹中的采购发票 PDF，支持无限层级的递归搜索。
2. 根据 PDF 所在的直接父文件夹名称匹配 Cost Center Account。
3. 使用 AI 提取采购发票信息。
4. 从本地资料匹配 Supplier、Purchase Account 和 Cost Center Account。
5. 按财务申报周期处理五个日期字段。
6. 根据 Stock Group 规则生成对应 GSCode。
7. 生成符合 QuickDice 要求的 18 列 Excel 明细。
8. 自动操作 QuickDice Windows 软件，填写采购发票、导入商品明细、上传 PDF 附件并保存。
9. 保存前核对 Item Code 和 Description，发现被覆盖或清空时执行经过验证的修复操作。
10. 处理网络异常、SQL Server 断连、数据重复和其他已经验证的错误。
11. 成功保存并核实凭证编号后，按照指定规则整理文件名和分析记录。
预期处理规模为每天 50–200 张发票。
优先使用免费或低成本技术：
- Python 作为核心开发语言。
- PySide6 构建现代 Windows GUI。
- SQLite 存储公司配置、任务队列、GSCode 进度和日志。
- pandas、openpyxl 处理参考资料与 Excel 模板。
- PyMuPDF 和适当的 OCR 工具解析 PDF。
- pywinauto 作为 Windows 桌面自动化的优先候选。
- PyAutoGUI 仅作为必要的备用操作方案。
- AI 接口采用可替换架构，支持本地识别及可选 GPT API。
模块应当解耦，方便以后添加新功能。
本阶段只开发软件基础框架，不进行真实 ERP 写入操作。
显示当前公司、发票数量、待处理任务、已完成任务、异常任务、执行进度和操作日志。
- 公司名称可以手动输入。
- 自动保存历史公司名称。
- 可以快速切换已经使用过的公司。
- 每家公司拥有独立的业务规则和数据文件配置。
提供三个目录入口：
- 原始发票目录
- 数据参考资料目录
- 分析结果目录
扫描原始发票目录时必须递归查找 PDF。
以用户选定的根目录为基准，保留所有相对路径。PDF 所在的直接父文件夹名称用于匹配 Cost Center。
分析结果目录必须镜像原始目录的相对层级。
支持导入三个本地参考文件：
- Suppliers
- Purchase Accounts
- Cost Centers
设计可扩展的数据解析和匹配接口。
用户可以选择月报、季报、每四个月、半年报和年报，以及目标录票月份。
月报跨月时，Voucher Date 和 Supply Date 使用目标月份第一天，Invoice Date、Effective Date 和 Due Date 保留发票日期。
其他申报周期当前使用统一原发票日期规则，允许后续按公司自定义。
提供以下默认分组：
Goods、Services、Rental Services、Technical Services、Project Support Services、Equipments Spare Parts、Goods2、Material。
用户还可以自定义新增分组。
每个分组有：
- 启用 / 禁用按钮。
- 被禁用时指定替代 Stock Group。
- GSCode 起始编号输入框。
启用状态下，正常使用对应分组，GSCode 默认留空。
禁用状态下，按用户指定的替代分组上传，并为属于原始分组的行项目按起始 GSCode 连续编号。
必须按公司和原始分组维护独立编号记录，防止断线、重试和重启时重复占用。
严格保留 A–R 共 18 列。
仅以下七个列位根据业务需要填写：
A：SlNo
B：Code
C：Description
D：UoM
E：Unit Price
J：Unit
Q：Qty Requested
其他 11 列必须保留为空，不能删除、错位或填入占位字符。
SlNo 必须是有效整数。
设计错误分类、截图记录、诊断日志、恢复策略和暂停机制。
异常修复必须具备可测试的接口，但本阶段不实现未经验证的 ERP 修复动作。
提供 Dry Run 模式，使用户可以在不操作真实 QuickDice 的情况下测试：
- 公司切换
- 目录扫描
- 成本中心匹配
- 日期转换
- Stock Group 规则
- GSCode 编号
- Excel 数据结构
- 任务队列及日志
代码应清晰模块化，使用类型标注，提供日志和异常处理。
重要数据不得因程序异常退出而丢失。
不得直接修改 QuickDice 数据库。
不得在未经验证的情况下自动 Verify、Approve 或 Post to Ledgers。
所有真实 ERP 写入功能必须在后续阶段明确启用。
请先完成：
1. 整体技术架构与项目目录设计。
2. 第一阶段的 Windows GUI。
3. 公司配置和 SQLite 持久化。
4. 文件夹递归扫描与路径镜像逻辑。
5. 日期、Stock Group 和 GSCode 规则模块。
6. Excel 18 列结构生成及自动化测试。
7. Dry Run 演示数据与运行日志。
8. README、安装依赖和本地启动说明。
先检查当前项目目录和运行环境，然后按模块实施。
不要一次性编写未验证的 QuickDice 自动点击脚本。
完成后说明已经实现的功能、测试结果、尚未实现的部分，以及进入第二阶段需要的真实样本和待确认事项。