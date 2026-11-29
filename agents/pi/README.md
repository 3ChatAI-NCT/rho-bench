# Pi 执行后端

这里只保留通用 Node 执行器及测试。规划和单题生产的 Python 实现在 `src/rho_bench/planning` 与 `src/rho_bench/production`，Prompt 随对应模块存放。

`stage.mjs` 接收一个明确的 spec：模型、Prompt、输入、允许读取的文件、输出 schema、时限及可选的会话检查点。工具只访问声明的材料；提交经 schema 和当前题目作者契约检查。完整结果、调用和失败证据写入独立输出目录。

- `conversation.mjs`：输入身份校验、同一作者上下文恢复。
- `transport.mjs`：暂时性服务故障的有限恢复。
- `stream-recovery.mjs`、`failed-response.mjs`：不完整响应与失败会话证据。
- `supervisor.mjs`：父任务存活监控。

不在请求中设置人工输出 token 上限；提供方自身容量仍生效。业务语义由 Agent 判断，结构验证不替代审核。

```bash
npm ci --prefix agents/pi
node --test agents/pi/*.test.mjs
```
