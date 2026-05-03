# SGCC 95598 for Home Assistant

把国家电网 `95598` 的电量、电费、余额和历史用电数据同步到 Home Assistant。

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/docker-GHCR-2496ED.svg)](#docker-镜像)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-MQTT%20Discovery-41BDF5.svg)](#home-assistant)

本项目会定时登录 [`95598`](https://95598.cn/)，获取余额、日/月/年用电量、电费和最近 90 天日历史，通过 MQTT Discovery 发布到 Home Assistant，并把结构化历史数据保存到本地 SQLite。

项目基于 [ARC-MX/sgcc_electricity_new](https://github.com/ARC-MX/sgcc_electricity_new) 整理和重构，在此向原作者表达谢意和致敬。

## 效果预览

<table>
  <tr>
    <td width="50%">
      <a href="examples/energy-dashboard/每日电费与用电量.png">
        <img src="examples/energy-dashboard/每日电费与用电量.png" alt="每日电费与用电量" width="100%" />
      </a>
    </td>
    <td width="50%">
      <a href="examples/energy-dashboard/实体.png">
        <img src="examples/energy-dashboard/实体.png" alt="实体展示" width="100%" />
      </a>
    </td>
  </tr>
  <tr>
    <td colspan="2">
      <a href="examples/energy-dashboard/能源面板.png">
        <img src="examples/energy-dashboard/能源面板.png" alt="能源面板" width="100%" />
      </a>
    </td>
  </tr>
</table>

详细配置和示例在 [examples/energy-dashboard](examples/energy-dashboard/)。

## 功能

- 自动同步国家电网 `95598` 账户数据。
- 通过 MQTT Discovery 自动创建设备和实体。
- 保存日/月/年历史数据到 SQLite。
- 提供最近 90 天日用电图表数据。
- 支持二维码登录兜底，可选 Telegram 推送登录二维码和数据停更告警。
- 支持可选谷、平、峰、尖分时细项实体。
- 使用 `Docker + Xvfb + Chromium + Selenium` 运行，尽量贴近真实浏览器环境。

## 适用条件

运行前需要准备：

- 国家电网 `95598` 账号：账号可登录，并且已经绑定户号、能查询电量电费。
- 系统环境：主要验证环境是 Linux + Docker；macOS / Windows / NAS 等环境只要能运行 Docker，理论上也可以使用，但不是主要验证路径。
- 运行方式：推荐 Docker / Docker Compose；预构建镜像发布 `linux/amd64` 和 `linux/arm64`。
- 系统资源：建议至少 `1 GB` 可用内存；使用预构建镜像建议预留 `3 GB+` 磁盘空间，本地构建建议预留 `5 GB+`。
- Home Assistant：需要启用 MQTT 集成。
- MQTT Broker：例如 Mosquitto；如果暂时不接 Home Assistant，可以把 `MQTT_HOST` 留空，只写入本地 SQLite。

## 快速开始

1. 准备配置文件。

```bash
cp example.env .env
```

2. 编辑 `.env`，至少填写：

```env
ACCOUNT="你的95598账号"
PASSWORD="你的95598密码"
MQTT_HOST="你的MQTT地址"
```

如果暂时不接 Home Assistant，可以留空：

```env
MQTT_HOST=""
```

3. 启动服务。

使用已发布镜像：

```bash
docker compose -f docker-compose.image.yml up -d ha-95598
docker compose -f docker-compose.image.yml logs -f ha-95598
```

本地构建：

```bash
docker compose up -d --build ha-95598
docker compose logs -f ha-95598
```

## 配置

主要配置都在 [example.env](example.env)，复制成 `.env` 后按注释修改。

你可以配置这些内容：

- `95598` 登录账号、密码，以及需要忽略的户号。
- Home Assistant / MQTT 发布地址、端口和认证信息。
- 每天同步次数、开始时间、失败重试次数和页面等待时间。
- 每次同步最近 `7` 天或 `30` 天日用电数据。
- 是否额外发布谷、平、峰、尖分时细项实体。
- 页面截图、错误快照和验证码调试图片保留天数。
- 登录失败时是否启用二维码兜底。
- 是否启用 Telegram 通知，当前用于推送登录二维码和数据停更告警。

电费估算使用 [tou_price_config.json](config/tou_price_config.json)。仓库内默认配置是四川居民分时电价示例，其他地区需要按当地规则调整后再使用日电费估算。

## Home Assistant

程序通过 MQTT Discovery 自动创建设备和实体，不需要手动写 `configuration.yaml`。

默认实体：

| 显示名 | 实体 ID |
| --- | --- |
| 电费余额 | `sensor.electricity_charge_balance_xxxx` |
| 最新日电量 | `sensor.last_electricity_usage_xxxx` |
| 最新日电费 | `sensor.last_electricity_charge_xxxx` |
| 总用电量 | `sensor.total_electricity_usage_xxxx` |
| 总电费 | `sensor.total_electricity_charge_xxxx` |
| 日用电历史 | `sensor.daily_electricity_history_xxxx` |
| 本月电量 | `sensor.month_electricity_usage_xxxx` |
| 本月电费 | `sensor.month_electricity_charge_xxxx` |
| 本年电量 | `sensor.yearly_electricity_usage_xxxx` |
| 本年电费 | `sensor.yearly_electricity_charge_xxxx` |

其中 `xxxx` 是户号后四位。Home Assistant 可能会在实体 ID 冲突时自动追加后缀，请以实际生成的实体 ID 为准。
设备名显示为 `95598-xxxx`。如果你之前已经创建过旧实体，HA 里的 `entity_id` 可能不会自动改名，需要删除旧实体后重新发现。

分时细项默认不发布。需要谷、平、峰、尖实体时，设置：

```env
PUBLISH_TOU_DETAIL_SENSORS=true
```

开启后会额外发布：

| 数据 | 实体 ID |
| --- | --- |
| 最新日谷/平/峰/尖电量 | `sensor.last_valley_electricity_usage_xxxx` / `sensor.last_flat_electricity_usage_xxxx` / `sensor.last_peak_electricity_usage_xxxx` / `sensor.last_tip_electricity_usage_xxxx` |
| 本月谷/平/峰/尖电量 | `sensor.month_valley_electricity_usage_xxxx` / `sensor.month_flat_electricity_usage_xxxx` / `sensor.month_peak_electricity_usage_xxxx` / `sensor.month_tip_electricity_usage_xxxx` |
| 本年谷/平/峰/尖电量 | `sensor.yearly_valley_electricity_usage_xxxx` / `sensor.yearly_flat_electricity_usage_xxxx` / `sensor.yearly_peak_electricity_usage_xxxx` / `sensor.yearly_tip_electricity_usage_xxxx` |

### 能源面板

Home Assistant 能源面板可以这样配置：

1. 打开 Home Assistant `设置` -> `仪表盘` -> `能源`。
2. 在“电网输入的能源”选择 `sensor.total_electricity_usage_xxxx`。
3. 成本跟踪选择“使用可跟踪总成本的实体”。
4. 成本实体选择 `sensor.total_electricity_charge_xxxx`。
5. “功率测量类型”可以先选“无供电传感器”。

`sensor.total_electricity_usage_xxxx` 是累计电量，单位是 `kWh`，适合能源面板。`sensor.last_electricity_usage_xxxx` 是最新单日用电量，不适合作为能源面板的电网输入累计实体。

### 日用电图表

`sensor.daily_electricity_history_xxxx` 的属性里包含最近 90 天真实日期数据，可用于 `apexcharts-card`。其中 `xxxx` 是户号后四位，请按实际实体 ID 替换。

完整示例和效果图放在 [examples/energy-dashboard](examples/energy-dashboard/)。里面包含可直接参考的图表 YAML、Home Assistant 能源面板截图和实体展示截图。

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

## 数据和文件

运行数据位于 `data/`：

| 文件 | 说明 |
| --- | --- |
| `homeassistant.db` | SQLite 历史数据 |
| `sgcc_cache.json` | 当前状态和同步进度 |
| `sgcc_session.json` | 登录会话 |
| `pages/` | 页面追踪和错误快照 |
| `login_qr_code.png` | 二维码登录临时文件 |

查看数据库：

```bash
docker compose run --rm ha-95598 python3 -m scripts.show_db
```

本地开发环境也可以运行：

```bash
.venv/bin/python -m scripts.show_db
```

## 更新

使用已发布镜像：

```bash
docker compose -f docker-compose.image.yml pull
docker compose -f docker-compose.image.yml up -d ha-95598
```

本地构建：

```bash
git pull
docker compose up -d --build ha-95598
```

## 开发和测试

开发模式会把整个仓库挂载进容器，改 Python 代码后重启容器即可。

```bash
docker compose -f docker-compose.dev.yml up -d --build ha-95598
docker compose -f docker-compose.dev.yml logs -f ha-95598
```

本地运行测试前，先准备 Python 依赖：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
```

代码检查：

```bash
python3 -m py_compile scripts/*.py scripts/captcha/*.py scripts/support/*.py tests/*.py
```

单元测试：

```bash
.venv/bin/pytest -q
```

## 常见问题

### 没有 MQTT Broker 能不能用

可以。

把 `MQTT_HOST` 留空，程序会同步数据并写入 SQLite，但不会在 Home Assistant 中创建设备和实体。

### 二维码在哪里

如果触发二维码登录，图片会保存到：

```text
data/login_qr_code.png
```

启用 Telegram 通知后，也可以推送二维码提醒。

### Telegram 会推送什么

当前 Telegram 通知只做两件事：

- 登录需要扫码时，推送登录二维码。
- 最新日电量日期落后超过 `STALE_DATA_ALERT_DAYS` 时，推送数据停更告警。

它不会推送余额不足、每日账单摘要或每次同步成功通知。

### 点选验证码能不能稳定通过

不能保证。

点选验证码是 best-effort 方案，当前会尽量按图形轮廓和相似度去匹配；但题型、背景和风控策略会变化，所以成功率不是固定值。低置信时程序会主动刷新验证码，必要时会回退到二维码登录。

### 为什么镜像比较大

当前镜像包含完整 Chromium、chromedriver、Xvfb、中文字体和验证码识别依赖。这样做的目标是让 Docker 内浏览器更接近真实桌面环境，减少登录阶段被风控误判的概率。
