# Examples

这里放的是可以直接参考的配置和效果图。

## `energy-dashboard`

适合想快速照着搭 Home Assistant 仪表盘的人。

包含内容：

- [`chart.yaml`](energy-dashboard/chart.yaml)：每日电费 + 每日用电量的 `apexcharts-card` 配置。
- [`每日电费与用电量.png`](energy-dashboard/每日电费与用电量.png)：图表效果截图。
- [`能源面板.png`](energy-dashboard/能源面板.png)：Home Assistant 能源面板配置参考。
- [`实体.png`](energy-dashboard/实体.png)：实体命名和展示效果参考。

使用方式：

1. 打开 `energy-dashboard/chart.yaml`。
2. 把里面的 `sensor.daily_electricity_history_xxxx` 换成你自己的实体 ID。
3. 把 YAML 粘到 Home Assistant 仪表盘里。
4. 参考截图检查样式和实体命名。

