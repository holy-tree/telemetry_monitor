# A2 验收报告：Basilisk 单次实验与自动评估

任务：[Taiga #26](http://10.110.34.83:9000/project/ad-agent-gym/task/26) · 复核日期：2026-12-02 · 实测代码：`2491229`

**结论：** 官方 Basilisk 陀螺仪已跑通「生成遥测 → 本地验证检测器 → ESA 自动评分 → 网页查看」。正常组 0 误报，偏置故障组检出 1/1；同配置、同种子复跑一致。**B/C 组契约签认和 C 组正式检测器联调待补。**

## 1. 实测结果

环境：Windows x64、Python 3.13.13、Basilisk 2.12.2、本地验证检测器 `startup-mad/v1`。两组均为陀螺仪 XYZ 三轴、10 Hz、12 秒、种子 42，关闭自动注入。故障组在本轮 `[5, 10)` 秒对 X 轴施加 `0.02 rad/s` 偏置。

| 场景 | 遥测帧数 | 实际故障 | 检出 / 漏报 / 误报 | F0.5 |
| --- | ---: | ---: | --- | ---: |
| 同工况正常对照 | 120 | 0 | 0 / 0 / 0 | 不适用 |
| X 轴偏置 | 120 | 1 | 1 / 0 / 0 | 1.000 |
| X 轴偏置复跑 | 120 | 1 | 1 / 0 / 0 | 1.000 |

两次故障运行的 120 帧读数逐帧一致，真值和预测相对本轮起点均为 `gyroscope_x [5, 10)` 秒；每次生成新的运行和评估 ID。环回测试确认三轮 UDP 各收到 120 帧，未携带故障标签。本地验证检测器的分数仅用于验证接口和流程。

## 2. 对照验收项

| #26 要求 | 证据与状态 |
| --- | --- |
| 真实 Basilisk 与短 `episode` | **通过本地验证。** 官方框架驱动陀螺仪，按配置自动停止；命令返回了评估 ID，ESA 页面可打开本次归档。 |
| Schema v0.1、输入校验、隔离真值 | **已实现，待 B/C 签认。** [接口文档](../ESA_evaluate/EVALUATION_API.md)约定 Unix 秒、通道及单位、区间 `[start_s, end_s)`；遥测缺测用 `null`。计划注入和实际生效真值分别保存。 |
| 实时遥测接入 C 组检测器 | **UDP 已验证，正式联调待补。** 测试接收端核对了会话和帧序号；本次评分使用本地验证检测器。已有实时出口，无需文件回放。 |
| 实验数据可追溯、重试不重复计数 | **通过回归验证。** 归档含实验/运行/报告 ID、配置、种子、版本、遥测、真值、预测及评分；重复提交同一报告保留同一评估 ID。 |
| 失败能定位 | **部分验证。** 回归测试模拟了 ESA 不可用和检测帧不足，并验证恢复后用原评估 ID 重试；Basilisk 异常退出、超时的专项演练待补。 |

## 3. 现场演示顺序

1. **跑短实验。** 在仓库根目录启动系统（首次安装见[项目 README](../README.md#快速开始)），再另开终端执行以下命令，每个场景一条命令：

   ```powershell
   uv run python run_system.py
   ```

   ```powershell
   uv run python run_episode.py normal
   uv run python run_episode.py fault
   ```

2. **展示网页证据。** 主工作台 `http://127.0.0.1:8000/` 选择陀螺仪，打开「评估记录 → 查看详情」。先在 ESA「曲线分析」展示故障组 X 轴、真值与预测，再切「指标结果」展示 **1/1 检出、0 漏报、0 误报**。正常组用表格展示 **0 误报** 即可。
3. **说明复现及边界。** 故障组再跑一次，比较相对时间、读数与评分。本次复跑中读数和故障时序一致，绝对开始时间和运行 ID 会重新生成。最后交代 B/C 签认、正式检测器联调和故障专项演练待补。

## 4. 提交附件

本次证据目录：[`runs/a2-verification-20261202-102920/`](../runs/a2-verification-20261202-102920/)。将报告、[故障曲线截图](../runs/a2-verification-20261202-102920/fault-curves.png)和[验证摘要](../runs/a2-verification-20261202-102920/verification.json)上传到 #26。需要核查原始数据时，再附 `results/` 中对应的归档 JSON 和 `system.log`。

| 场景 | 评估 ID（对应 `results/<ID>.json`） |
| --- | --- |
| 正常组 | `a94f95c6f0a84dcda56ff8c0a6af5b4d` |
| 故障组 | `59594bc7308440aba9c51ccbb9c0bada` |
| 故障复跑 | `401d27478f9b4193aabad26badca3002` |

要用已有归档演示，启动时指定 `uv run python run_system.py --run-dir runs/a2-verification-20261202-102920`，再打开 [故障组曲线](http://127.0.0.1:5000/?evaluation_id=59594bc7308440aba9c51ccbb9c0bada#curves)。回归复核命令：

```powershell
uv run --locked python -B -m pytest -q telemetry_monitor/tests/test_experiments.py telemetry_monitor/tests/test_udp_publish.py ESA_evaluate/tests/test_evaluation_api.py ESA_evaluate/tests/test_simulation_curves.py
```

本次上述回归 **20 项通过**。
