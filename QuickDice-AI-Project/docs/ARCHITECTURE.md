# 第一阶段架构

UI 只负责输入、展示和后台线程调度。`DryRunService` 调用扫描器、规则函数、匹配器、导出器和 Store。任何业务层都不查找 ERP 窗口；`LiveErpDisabled` 只有明确拒绝实现。GPT adapter 同样明确拒绝调用。未来识别器可实现 `RecognitionProvider`，OCR 可实现 `OcrProvider`，ERP 可实现 `ErpAdapter`，无需把自动化动作放入 UI。

默认数据域按 company_id 划分。companies 保存名称和 JSON 配置；stock_rules 保存分组/替代/种子/下一偏移；recovery_rules 保存模拟策略；tasks 保存源路径、相对路径、指纹及状态；code_allocations 以公司、模式、任务及行作为幂等键，并对公司/模式/编号做唯一约束；events 保存结构化上下文。模式当前由 CHECK 约束限定 DRY_RUN。

每个 SQLite 操作使用独立连接，外键开启，WAL，30 秒 busy timeout；分配编号与写偏移在同一个 BEGIN IMMEDIATE 事务内。GUI 使用 QThread，不共享跨线程 SQLite 连接。任务状态与事件写入同一事务，导出后只把任务标为 SIMULATED，不会产生 SAVED 或 POSTED 状态。

状态主流程：QUEUED → RUNNING → SIMULATED。异常路径 RUNNING → ERROR → RECOVERING → QUEUED；不可恢复时转 PAUSED。人工确认后 PAUSED → QUEUED。同内容副本为 DUPLICATE，禁止自动恢复。应用启动时将中断的 RUNNING/RECOVERING/ERROR 转成 PAUSED。实例锁防止多窗口重复执行同数据库任务。

原资料只读。扫描拒绝跟随目录联接/符号链接；结果目录不可与输入/参考/五个原始目录互相包含。导出命名包含完整原文件名、明确 dryrun 后缀和随机批次，保留任意深度的相对目录。源文件 SHA-256 在执行前重新核对；导出失败不释放已预约编号，重试复用预约。XLSX/JSON 在本地临时文件完成并验证后原子替换。

第一阶段并不提供税务判断。模拟数据源独立于真实 PDF 文本，GUI 提示、商品 Description、Sheet 名、文件后缀、工作簿属性及 JSON 均保留模拟标记。真实 PDF 本地文本检查返回 OCR 标记，不会调用模拟识别补出“真实字段”。

后续扩展建议：独立生产编号命名空间与迁移；OCR 输出逐字段证据和人工复核；财务金额校验；经测试公司验证的 pywinauto adapter；真实 UI 控件定位与截图证据；保存前检查及保存后凭证号确认；最后再启用原件整理。当前不会静默启用预留接口。
