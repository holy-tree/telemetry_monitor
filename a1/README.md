# A1 交付入口

**交这一份：** [A1-验收包.zip](out/acceptance/A1-验收包.zip)。解压后先看 `A1_report.md`，需要核对时再看 `evidence/` 里的两组样本和评分记录。

两组都是同配置、同种子的陀螺仪数据：一组正常，一组加 X 轴偏置。模拟器输出 `telemetry.csv`（Unix 秒、原始通道和数值）；检测器只读取遥测和采样配置，输出 `predictions.json`。`truth.json` 只记已生效区间，`injections.json` 单独记注入计划。`request.json` 是可以直接提交给 ESA 的完整评分请求。

当前使用临时检测器；正式验收还需 C 组原版检测器复跑，并确认 Basilisk 运行桩与评测工具是否满足要求。

## 重新生成

将 `telemetry_monitor` 和 `ESA_evaluate` 放在同级目录，在 `telemetry_monitor` 仓库根目录执行：

```powershell
uv run python -B a1/run_a1.py
```

以上命令本地调用 ESA 的 Flask 路由。联调时在 `ESA_evaluate` 根目录用 `uv run app.py` 启动服务，再给上述命令加 `--esa-url http://127.0.0.1:5000`，走实际 HTTP。请求字段见 ESA 仓库的 `EVALUATION_API.md`。
