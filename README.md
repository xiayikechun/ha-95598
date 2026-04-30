# SGCC 95598 for Home Assistant

把国家电网 95598 的电量、电费和余额同步到 Home Assistant。

项目会定时登录 `95598`，获取余额、日/月/年用电量、电费和最近 90 天日历史，通过 MQTT Discovery 发布到 Home Assistant，并把历史数据保存到本地 SQLite。

本项目基于 [ARC-MX/sgcc_electricity](https://github.com/ARC-MX/sgcc_electricity_new) 整理和重构。

## 目录

- [功能](#功能)
- [准备工作](#准备工作)
- [部署](#部署)
- [配置](#配置)
- [Home Assistant](#home-assistant)
- [数据和文件](#数据和文件)
- [开发和测试](#开发和测试)
- [常见问题](#常见问题)

## 功能

- 自动抓取国家电网 `95598` 账户数据
- 发布 Home Assistant MQTT Discovery 实体
- 保存日/月/年历史数据到 SQLite
- 支持最近 90 天日用电图表数据
- 支持二维码登录兜底
- 支持可选 Telegram 通知
- 支持可选谷平峰尖分时细项实体
- 使用 `Docker + Xvfb + Chromium + Selenium` 运行

## 准备工作

需要：

- Docker / Docker Compose
- 可登录的国家电网 `95598` 账号

接入 Home Assistant 还需要：

- Home Assistant MQTT 集成
- MQTT Broker，例如 Mosquitto

没有 MQTT Broker 时，也可以把 `MQTT_HOST` 留空。程序会继续抓取数据并写入 SQLite，但不会发布 Home Assistant 实体。

常见 MQTT 方案：

- Home Assistant OS / Supervised：安装 Mosquitto Broker add-on
- Docker：单独运行一个 Mosquitto 容器
- 已有 MQTT 服务：直接填写它的主机名或 IP

## 部署

1. 准备配置

```bash
cp example.env .env
```

编辑 `.env`，至少填写：

```env
ACCOUNT="你的95598账号"
PASSWORD="你的95598密码"
MQTT_HOST="你的MQTT地址"
```

如果暂时不接 Home Assistant，可以留空：

```env
MQTT_HOST=""
```

2. 使用现成镜像启动

```bash
docker compose -f docker-compose.image.yml up -d ha-95598
docker compose -f docker-compose.image.yml logs -f ha-95598
```

3. 或者本地构建启动

```bash
docker compose up -d --build ha-95598
docker compose logs -f ha-95598
```

## 配置

常用配置：

| 配置 | 说明 |
| --- | --- |
| `ACCOUNT` | 国家电网 `95598` 账号 |
| `PASSWORD` | 国家电网 `95598` 密码 |
| `MQTT_HOST` | MQTT Broker 地址。留空则不发布 Home Assistant 实体 |
| `MQTT_PORT` | MQTT Broker 端口，默认 `1883` |
| `DB_NAME` | SQLite 数据库文件名 |
| `DAILY_USAGE_WINDOW_DAYS` | 每次同步最近多少天的日用电数据，支持 `7` 或 `30` |
| `PUBLISH_TOU_DETAIL_SENSORS` | 是否发布谷平峰尖细项实体 |
| `NOTIFIER` | 通知器，支持 `none` / `telegram` |

一般不用改：

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `MQTT_DISCOVERY_PREFIX` | `homeassistant` | Home Assistant MQTT Discovery 前缀 |
| `MQTT_STATE_PREFIX` | `sgcc_electricity` | 状态 topic 前缀 |
| `TRACE_RETENTION_DAYS` | `7` | 页面追踪和错误快照保留天数 |
| `RETRY_TIMES_LIMIT` | `3` | 抓取失败重试次数 |
| `RETRY_WAIT_TIME_OFFSET_UNIT` | `5` | 页面操作等待时间 |

完整模板见 [example.env](example.env)。

## Home Assistant

程序通过 MQTT Discovery 自动创建设备和实体。

默认实体：

- 余额
- 最新日电量
- 最新日电费
- 总累计电量
- 总累计电费
- 最近 90 天日用电历史
- 本月电量 / 电费
- 本年电量 / 电费

分时细项默认不发布。需要谷、平、峰、尖实体时，设置：

```env
PUBLISH_TOU_DETAIL_SENSORS=true
```

### 日用电图表

`sensor.daily_electricity_history_xxxx` 的属性里包含最近 90 天真实日期数据，可用于 `apexcharts-card`：

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: 日用电量
graph_span: 90d
span:
  end: day
series:
  - entity: sensor.daily_electricity_history_8360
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
| `sgcc_cache.json` | 当前状态和抓取进度 |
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

把 `MQTT_HOST` 留空，程序会抓取数据并写入 SQLite，但不会在 Home Assistant 中创建设备和实体。

### 二维码在哪里

如果触发二维码登录，图片会保存到：

```text
data/login_qr_code.png
```

启用 Telegram 通知后，也可以推送二维码提醒。
