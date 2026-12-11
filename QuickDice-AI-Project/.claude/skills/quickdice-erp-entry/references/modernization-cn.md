# code-modernization 中文用法（由 AI 代为调用）

用户不打英文命令，也不看英文原文。规则：

1. 用户用中文提出需求，AI 按下表选命令，**自己用 Skill 工具调用**（插件需已安装；没装就提示用户点安装卡片）。
2. 命令产出的英文报告由 AI 读完，**只用中文向用户汇报结论**：发现了什么、建议做什么、需要用户拍板什么。不贴大段英文原文。
3. 会改代码的命令（`modernize-transform`）属于正式改动：先给中文方案，用户同意后再执行；执行时仍按本 skill 的「步骤」与 HARD-RULES 约束，ERP 链路改动仍需真票验证。
4. 只读类命令（体检、画图、提取规则、出方案、查进度）可以直接调用，不用先问。

| 用户可能这么说 | 调用 | 会不会改代码 | 本项目何时用 |
|---|---|---|---|
| 检查一下环境 / 能不能开始重构 | `modernize-preflight` | 否 | 第 3 阶段开始前 |
| 给项目做个体检 / 评估一下代码 | `modernize-assess` | 否 | 第 3 阶段开始前 |
| 画一下模块关系 / 看看 erp_entry 依赖了谁 | `modernize-map` | 否 | 拆 `scripts/erp_entry.py` 之前 |
| 把代码里的业务规则挖出来 / 和 HARD-RULES 对一对 | `modernize-extract-rules` | 否 | 结果要与 docs/HARD-RULES.md 交叉核对，缺的补成 R-xx 草稿（未实测的标「推断」） |
| 出个改造方案 / 分几步改 | `modernize-brief` | 否 | 体检之后 |
| 按方案改第 X 个模块 / 拆 erp_entry | `modernize-transform` | **会** | 方案经用户同意后，一次一个模块 |
| 查一下安全问题 | `modernize-harden` | 否（只出补丁建议） | 做授权、诊断包之前 |
| 改造进行到哪一步了 | `modernize-status` | 否 | 随时 |
| 推倒重写 | `modernize-reimagine` | — | **本项目不用**（只增强不替换已实测行为） |
| 升级到新版本 | `modernize-uplift` | — | 暂不用（Python / PySide6 版本升级才需要） |
