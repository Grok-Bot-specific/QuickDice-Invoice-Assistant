# CLI-Anything / QuickDice PoC

日期：2026-10-30（Asia/Riyadh）。项目：`E:\QuickDice-AI-Project`。

## 结论

建议 **B：保留 Harness 方法与本次精简 CLI，经过项目专属适配后再考虑正式采用**。
CLI 入口的价值已获得真实证据；官方自动生成的说明不能未经核查直接使用。
没有重构 GUI、复制识别业务逻辑、操作 ERP 或公开私有源码。

## 1–2. 安装与版本

CLI-Anything 官方仓库已下载到 `.experiments/CLI-Anything`，固定 commit
`34f519533bc175d2fe287ab8316b0dd99bb9cc43`；这是本次实际获取的 main HEAD，
不是未经核实的版本名称。许可证 Apache-2.0。

审阅后执行官方 `codex-skill/scripts/install.ps1`，安装到
`C:\Users\user\.codex\skills\cli-anything`，未覆盖既有 Skill。
20 项安装资源与官方源文件的 SHA-256 一致。Python 3.12.14，Windows 11
10.0.26300。开始时间和环境记录见 reports/BASELINE.json、ENVIRONMENT.json。

**本会话未重启 Codex，未宣称验证了重启后的自动发现。** 为避免中断正在执行的
实验，本次直接阅读已安装/官方仓库中的完整 HARNESS.md、build、validate、
Skill 生成及打包文档完成实验。用户下次重启 Codex 后可自动发现已安装 Skill。

官方依据：[Codex 安装方法](https://github.com/HKUDS/CLI-Anything#-codex-experimental-community)、
[本次固定版本 HARNESS.md](https://github.com/HKUDS/CLI-Anything/blob/34f519533bc175d2fe287ab8316b0dd99bb9cc43/cli-anything-plugin/HARNESS.md)。

## 3–5. 生成来源与需要修订的地方

CLI-Anything 是指导编码 Agent 的 Skill/方法及辅助脚本集合。本次 **Codex 按方法
编写** QuickDice 专属适配代码，不存在另一个无需 Agent 的程序自动转换全部源码。

| 产物 | 实际来源 |
| --- | --- |
| namespace 目录、setup.py、quickdice_cli.py、core/service.py、utils/quickdice_backend.py | Codex 按 HARNESS 方法与用户边界实现 |
| utils/repl_skin.py | 从官方 commit 原样复制；保留 Apache 许可证 |
| 初版 SKILL.md | 实际执行官方 skill_generator.py 生成 |
| 最终 SKILL.md 两份 | 对生成结果作项目专属修订，内容保持一致 |
| 测试、acceptance.py、安装脚本、文档 | 本次实现与验证 |

官方 Skill 初稿列出了不存在的 `project new`、`project info`、50 级 undo/redo，
并建议从 PyPI 安装私有包。均已纠正；原稿只保存在
`reports/SKILL-GENERATED-UNREVIEWED.md` 作为实验问题证据，不能作为 Agent 指令。
还补齐了批次授权、费用未知、stdout JSON 错误协议、不可宣称财务审核完成等边界。

用户要求的七命令范围优先于通用模板：不添加项目编辑器、撤销栈、预览服务或
ERP 操作。REPL 只复用相同命令，不建立第二套持久状态，且不保存输入历史。

## 6. 原代码修改

**0 个主项目源码/旧测试/旧脚本/依赖配置文件修改**，有执行前后哈希校验。
所有新增实现位于 `agent-harness`，官方工具与独立运行环境位于 `.experiments`。
唯一用户级安装是已授权的 CLI-Anything Skill。没有修改全局 PATH。

`quickdice invoice process --all` 直接调用 GUI 同样使用的 `fast_batch.execute`，
继而复用 fast_live/fast_ai/fast_ocr/fast_policy/fast_refinement/fast_official、
原有公司配置、编号事务和 A–Q Excel。CLI 不实现任何 Unit/Code/价格/数量规则。
只读命令复用 Store 方法并使用 SQLite 只读连接，不初始化或迁移数据库。
处理命令沿用核心对现有缓存索引的正常更新，没有在业务目录生成实验报告。

## 7–8. 命令与 JSON

```powershell
# 无需打开 GUI；从项目目录直接运行
.\agent-harness\quickdice.cmd --json status
.\agent-harness\quickdice.cmd --json company list
.\agent-harness\quickdice.cmd --json invoice scan
.\agent-harness\quickdice.cmd --json invoice process --all
.\agent-harness\quickdice.cmd --json invoice status
.\agent-harness\quickdice.cmd --json errors list
.\agent-harness\quickdice.cmd --json results path
```

把 `.experiments\cli-venv\Scripts` 加到当前终端 PATH 后可直接用 `quickdice`；
同时安装了方法标准名称 `cli-anything-quickdice`。入口已通过实际进程调用验证。

全局参数 `--json`、`--verbose`、`--company ID` 放在子命令之前。
JSON v1 固定含 success/command/data/warnings/errors，错误附
error_code/message/retryable。帮助是普通文本。退出码 0 成功，1 失败/不完整，
2 参数错误，130 已取消。查询异常列表成功不代表列表中没有业务问题。

process --all 明确授权当前公司已扫描目录的批处理；Agent 必须先取得用户对该
范围的授权。有效缓存复用；新内容可能上传至已配置 Gemini 并产生未知费用。
本次任务已授权既有五张真实发票的 CLI 实验。未读取或输出密钥；只有核心在
缓存缺失时才访问原有 Windows 凭据存储。重复执行不强制重试状态不明的请求。

## 9–11. 真实五票、GUI 一致性及幂等

实际重新扫描：5 张 PDF、6 页。以下数字来自 CLI 返回，不是写死的处理逻辑。

| PDF | 商品行 | 结果 |
| --- | ---: | --- |
| 26-01104 2026-10-4.pdf | 8 | generated_with_warnings |
| 4596-ROM26-42282 2026-10-3.pdf | 1 | generated_with_warnings |
| 91 2026-10-1.pdf | 1 | generated_with_warnings |
| INV-000612 2026-10-4.pdf | 1 | generated_with_warnings |
| RN2026-001667 2026-10-3.pdf | 4 | generated_with_warnings |

两次 process 均成功处理 5 张、生成/复用 5 份 Excel，共 15 行，失败 0。
每个 XLSX 的路径、文件哈希、所有单元格值/类型/格式、17 列布局与 A4 最终版本
一致。包括 Code、Description、D=1、Unit Price、J Unit、Q Quantity；十个空列不变。
五份 PDF 哈希不变。正式 Excel 清单、原始 AI 响应/提取证据、公司配置及编号
账本内容均不变。新增 API 请求尝试 **0**；不是新的模型识别准确率或免费调用证明。

全部五票附有现有业务警告：包括 OCR 描述候选差异、轴承 PCS 推断、缺少 Code，
以及 Geotextile Unit 仍为空。这些警告未阻断七字段文件，也未当成已完成财务审核。
逐票完整警告见 reports/09-final-status.json；仅从 CLI 获取的回答保存在
reports/REAL-ACCEPTANCE.json 的 json_only_answer 中。

结果目录：
`E:\QuickDice-AI-Project\analysis result\company-d4735e3a265e16ee\QUICKDICE-EXPORT`。

证据：01-status.json 至 09-final-status.json、REAL-ACCEPTANCE.json。
全程未用 QuickDice GUI、截图或鼠标。对比基线为 A4 已验证的 GUI 共享核心结果；
没有声称本次重新点击了 GUI 或重新做了云端识别。

## 12. 操作与性能

| 测量 | 本次观察 |
| --- | ---: |
| CLI 启动/帮助 | 0.90 秒 |
| 全目录扫描 | 15.78 秒 |
| 首次 CLI 处理（复用既有 AI/OCR） | 21.60 秒 |
| 重复 CLI 处理 | 9.41 秒 |
| 后续逐票状态查询 | 4.16–4.43 秒 |

测量时同时运行回归测试，会受磁盘和系统缓存影响，不作吞吐性能承诺。
没有本次 GUI 秒级基准，不能据此声称识别算法因 CLI 变快。
GUI 原路径约为打开应用→总控制台→开始→查看；CLI 可一次 process 返回最终汇总、
逐票警告和结果目录。建议 Agent 先 scan 确认范围，再 process；完整实验还执行
了状态、公司、异常、结果路径及重复验证。截图与鼠标操作次数均为 0。

## 13–14. 采用建议与下一阶段边界

CLI 对 Agent 比界面操作更直接、可检查；建议保留本薄适配层作为后续评估基础。
选择 B 的原因是官方通用模板需要项目级修订，不能据其自动文档就认定生产可用。
这不否定 CLI-Anything 的方法价值：复用后端、JSON、安装命令测试、输出回读和
Skill 交付均有帮助。下一阶段若决定采用，优先冻结 JSON 契约并完善并发观察、
取消和实际失败恢复测试，再规划独立 ERP Adapter。

未来 ERP Adapter 应作为核心下的独立受控服务，由 GUI/CLI 共用；单独定义授权、
实际写入回执与幂等边界，识别/Excel 生成成功不能授予 ERP 写入权。这里只提出
接口方向，没有创建 ERP Adapter、检查 ERP 控件或执行任何 ERP 操作。

## 测试、空间与尚未验证

测试及清理最终统计由 reports/FINAL-SUMMARY.json 与末尾验收记录给出。
完整原始 pytest XML/输出保留在 reports，不用合成结果替代真实五票验收。

限制：本次真实过程全部复用 A4 有效缓存，未额外实测新云端请求/远端故障；
取消为请求结束后的合作式暂停，不能撤回已经发出的请求；处理中状态读取现有
锁和日志，没有新建调度服务；API 仍由现有已验证 Gemini 路径决定，不扩大平台范围。
Codex 重启后的 Skill 自动发现尚待用户重启验证。没有 ERP 接受性或财务准确率结论。

卸载可移除隔离环境、agent-harness、官方实验仓库及用户级 CLI-Anything Skill；
无需回滚主源码或业务数据库。正式输出、原件和历史资料不得随实验卸载而删除。


## 最终验收记录

- 原有完整回归：424 项实际执行，首次 423 通过、1 失败（受限环境无法写入 Windows 隔离测试凭据）。
- 使用正常 Windows 用户权限，只复测同一项未修改的凭据测试：1 通过；随机测试凭据创建后已删除，没有读取真实 API Key。
- 原有用例最终状态：424 通过；本次 CLI 专项最终一次运行：35 通过；合计 459 个独立用例，0 跳过。
- `reports/TEST-RESULTS.xml` 是按用例标识合并的最终状态，包含原始报告来源属性，**不是一次运行 459 项**。首次失败、复测及完整 CLI 输出分别保留。
- 210 个主源码/旧测试/旧脚本/依赖配置文件与执行前哈希一致；原有测试未删除、弱化或跳过。
- 实际五张 PDF、六页、15 行；两次 CLI process 均复用五份 Excel，新增 API 请求尝试 0。所有业务单元格/格式、文件哈希、原始证据和编号账本一致。
- 在 `E:/`（项目之外）执行已安装命令也成功。没有使用 GUI、截图或鼠标来获得实验答案。
- 清理 3,578 个本次实验/测试派生文件，文件总字节 96,277,577（91.82 MiB）。其中官方示例 40,161,631 字节、已通过的 CLI 测试临时文件 17,213,372 字节、原有全回归本轮临时文件 38,902,574 字节。清理均先列清单，逐路径核对；0 个原始业务文件删除。此为删除文件的逻辑字节总量，不冒充整个磁盘并发使用下的净可用空间变化。
- 官方实验仓库清理后约 54.7 MB（含固定 commit 的 Git 数据）；CLI 隔离环境约 28.8 MB。主虚拟环境未重建或升级。完整依赖版本、许可证元数据及空间统计见 reports。
- 重启后的 Codex Skill 自动发现未验证；CLI 程序本身已完成实际运行验收。

### 交付入口

- `quickdice.cmd`：Windows 调用入口。
- `skills/cli-anything-quickdice/SKILL.md`：已经校正的 Agent 使用说明。
- `reports/REAL-ACCEPTANCE.json`：真实五票、两次处理及逐单元格一致性证据。
- `reports/AGENT-JSON-ANSWER.md`：仅根据 CLI JSON 给出的批次答案。
- `reports/TEST-RESULTS.xml`：最终独立用例状态；原始各次 XML 与输出同目录保留。
- `reports/EXPERIMENT-CLEANUP-PLAN.json`、`TEST-CLEANUP-PLAN.json`、`CORE-TEMP-CLEANUP-PLAN.json` 及对应 RESULT：清理清单和结果。

PoC 已停止。不进入 ERP 自动化。
