# 内置仿真模型

本目录是项目运行所需的模型副本，已与原始实验目录解耦。运行时不再读取仓库中的其他文件夹。

| 内容 | 来源 |
| --- | --- |
| `gyro.py`、`accelerometer.py`、`magnetometer.py`、`star_tracker.py`、`sun_sensor.py`、`sensor_noise.py`、`basilisk/` | `姿态传感器&角速度传感器/hjn-code(1)` 中的传感器退化与噪声模型，以及独立运行所需的框架桩。 |
| `pack/` | `锂电池/stk_battery_degradation_release_A_20260718/code/portable/src/battery_operation` 中的 SOC、开路电压和限充模型。 |

移植时只改了两处：传感器模型中的框架导入改为包内相对导入；电池模块保持原有相对导入。数值逻辑未修改。更新原始模型后，需要把对应文件重新同步到这里。
