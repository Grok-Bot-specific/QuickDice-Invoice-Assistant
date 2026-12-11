# 失败样本记录

本 skill 用错一次，就在这里记一行，再改对应的位置。

五类失败：
1. missed-trigger：该触发没触发
2. stole-task：不该触发却抢了任务
3. tool-failed：工具或命令失败
4. wrong-params：参数用错（如测试命令、路径、票号）
5. schema-violation：输出没按 SKILL.md「输出」格式

修正位置：description / 正反例 / 步骤 / 分层地图 / 校验

| 日期 | 用户输入 | 期望 | 实际 | 类别 | 改哪里 | 状态 |
|---|---|---|---|---|---|---|
| | | | | | | open / fixed / verified |

常见对应：
- missed-trigger → 在 description 补用户真实说法，加正例
- stole-task → description 加 "Do not use for"，加反例
- tool-failed → 步骤里加重试上限与降级
- wrong-params → 更新 references/layer-map.md
- schema-violation → 收紧「输出」格式

改完重跑这条失败样本和全部正反例，全部通过才标 verified。
指标（目标值由用户定，不自行编数字）：触发准确率、一次通过率、需要用户返工的次数。
