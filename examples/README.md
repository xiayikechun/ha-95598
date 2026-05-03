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

## 能源面板

Home Assistant 能源面板可以这样配置：

1. 打开 Home Assistant `设置` -> `仪表盘` -> `能源`。
2. 在“电网输入的能源”选择 `sensor.total_electricity_usage_xxxx`。
3. 成本跟踪选择“使用可跟踪总成本的实体”。
4. 成本实体选择 `sensor.total_electricity_charge_xxxx`。
5. “功率测量类型”可以先选“无供电传感器”。

`sensor.total_electricity_usage_xxxx` 是累计电量，单位是 `kWh`，适合能源面板。`sensor.last_electricity_usage_xxxx` 是最新单日用电量，不适合作为能源面板的电网输入累计实体。

## 日用电图表

`sensor.daily_electricity_history_xxxx` 的属性里包含最近 90 天真实日期数据，可用于 `apexcharts-card`。其中 `xxxx` 是户号后四位，请按实际实体 ID 替换。

下面是最小示例，前提是已经安装 `apexcharts-card`，并且该实体属性里存在 `series` 列表：

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: 日用电量
graph_span: 90d
span:
  end: day
series:
  - entity: sensor.daily_electricity_history_xxxx
    name: 用电量
    type: column
    data_generator: |
      const series = entity.attributes.series || [];
      return series.map((item) => [new Date(item.date).getTime(), item.usage]);
```
