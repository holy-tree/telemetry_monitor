# 内置仿真模型

本目录是项目运行所需的模型副本，已与原始实验目录解耦。运行时不再读取仓库中的其他文件夹。

| 内容 | 来源 |
| --- | --- |
| `gyro.py`、`accelerometer.py`、`magnetometer.py`、`star_tracker.py`、`sun_sensor.py`、`sensor_noise.py`、`basilisk/` | `姿态传感器&角速度传感器/hjn-code(1)` 中的传感器退化与噪声模型，以及独立运行所需的框架桩。 |
| `pack/` | `锂电池/stk_battery_degradation_release_A_20260718/code/portable/src/battery_operation` 中的 SOC、开路电压和限充模型。 |

移植时只改了两处：传感器模型中的框架导入改为包内相对导入；电池模块保持原有相对导入。数值逻辑未修改。更新原始模型后，需要把对应文件重新同步到这里。

## Basilisk 运行桩怎么工作

- `basilisk/architecture/sysModel.py` 提供模型继承需要的 `SysModel`（只初始化 `ModelTag` 和 `moduleID`）。`messaging.py` 提供消息类型占位：读端默认未连接，写端默认丢弃，所以没有外部仿真进程发送输入或接收输出。
- 实际时钟由 [`Simulator`](../core.py) 驱动。每帧按 `seq / 采样率` 得到内部仿真时间，[`sources.py`](../sources.py) 计算简化工况并直接调用传感器模型的 `Reset`、`UpdateState` 和读数接口。例如陀螺仪根据简化轨道相位计算机动和温度，再取模型偏置叠加噪声；太阳敏感器用内存中的输入、输出替代消息对象。
- 模型给出读数后，`Simulator` 注入故障，再通过 SSE 或 UDP 输出。用根目录的 `run_system.py` 启动时，陀螺仪改由 `basilisk_runtime/worker.py` 驱动：它在独立环境加载官方 Basilisk，按纳秒时钟推进航天器动力学，再读取机体角速度。其余设备仍使用内置模型；电池走自身的 SOC、电压和限充模型。
