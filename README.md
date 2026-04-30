# 国家电网电量抓取

这个项目通过 Selenium 登录国家电网 `95598` 网站，抓取余额、年/月/日用电量和最新日电费，并通过 MQTT Discovery 接入 Home Assistant，同时将历史数据写入 SQLite。谷平峰尖分时明细默认不发布，可按需开启。

项目定位：

- 它是一个长期运行的服务，不是 Python SDK
- 它面向国家电网 `95598` 和 Home Assistant 用户
- 默认输出是 MQTT Discovery，默认本地存储是 SQLite
- 它追求部署简单、流程稳定、可长期维护，不追求做成通用爬虫框架

虽然项目本身定位是专用服务，但点选验证码求解部分做了独立分层：

- `scripts/captcha/solver.py`：与站点无关的点选图像求解器
- `scripts/captcha/tencent.py`：腾讯点选验证码页面适配层

后续如果单独开源点选验证码求解能力，可以直接从这两层继续拆分。

通知部分也做成了可插拔设计：

- `scripts/support/notifier.py`：通知接口和实现工厂
- 默认 `NoopNotifier`
- 可选 `TelegramNotifier`

当前项目只保留一套浏览器运行方案：

- `Xvfb + 非 headless Chromium`
- Selenium

但运行方式分成两条明确路径：

- 默认部署：镜像内置代码，只挂载 `data/` 和 `config/`
- 本地开发：通过 `docker-compose.dev.yml` 挂载整个仓库

## 适用范围

- 适用于国家电网 `95598`
- 适合 Docker 独立部署
- 适合通过 MQTT 接入 Home Assistant

不适用的方向：

- 通用电力平台 SDK
- 通用验证码框架
- 多后端适配中间层

## 功能

Home Assistant 中会创建这些实体：

| 实体 entity_id | 说明 |
| --- | --- |
| `sensor.electricity_charge_balance_xxxx` | 电费余额/应交金额，单位元 |
| `sensor.last_electricity_usage_xxxx` | 最新一天用电量，单位 kWh |
| `sensor.last_electricity_charge_xxxx` | 最新一天电费，单位元 |
| `sensor.total_electricity_usage_xxxx` | 总累计用电量，单位 kWh，按 `monthly_usage` 全历史汇总 |
| `sensor.total_electricity_charge_xxxx` | 总累计电费，单位元，按 `monthly_usage` 全历史汇总 |
| `sensor.daily_electricity_history_xxxx` | 最近 90 天日用电历史数据源，属性里包含按真实日期排序的 `series` |
| `sensor.yearly_electricity_usage_xxxx` | 本年累计用电量，单位 kWh |
| `sensor.yearly_electricity_charge_xxxx` | 本年累计电费，单位元 |
| `sensor.month_electricity_usage_xxxx` | 本月累计用电量，单位 kWh |
| `sensor.month_electricity_charge_xxxx` | 本月累计电费，单位元 |
| `sensor.last_valley_electricity_usage_xxxx` | 最新一天谷段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.last_flat_electricity_usage_xxxx` | 最新一天平段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.last_peak_electricity_usage_xxxx` | 最新一天峰段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.last_tip_electricity_usage_xxxx` | 最新一天尖段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.month_valley_electricity_usage_xxxx` | 本月累计谷段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.month_flat_electricity_usage_xxxx` | 本月累计平段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.month_peak_electricity_usage_xxxx` | 本月累计峰段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.month_tip_electricity_usage_xxxx` | 本月累计尖段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.yearly_valley_electricity_usage_xxxx` | 本年累计谷段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.yearly_flat_electricity_usage_xxxx` | 本年累计平段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.yearly_peak_electricity_usage_xxxx` | 本年累计峰段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |
| `sensor.yearly_tip_electricity_usage_xxxx` | 本年累计尖段用电量，默认关闭，开启 `PUBLISH_TOU_DETAIL_SENSORS=true` 后可见 |

SQLite 数据库位于 `data/homeassistant.db`，当前固定三张表：

- `daily_usage`
- `monthly_usage`
- `yearly_usage`

## 抓取与计算逻辑

项目现在只保留自动抓取链路。

每天抓取两类页面：

1. `electricityCharge`
- 余额
- 本年累计用电量/电费
- 本年各月总用电量/电费
- 最近 7/30 天总用电量
- 最新一天谷平峰尖
- 最新一天电费按 `config/tou_price_config.json` 计算

2. `electricitySummary` / `totalbill`
- 已出账月份的月分时电量
- 月账单电费和总用电量
- 账单月详情补齐后写入 `monthly_usage`

汇总规则：

- `daily_usage`
  - 每天抓
  - 保存历史每天数据
- `monthly_usage`
  - 每天更新当前年各月总量/电费
  - 当前月实时值由 `daily_usage` 汇总覆盖
  - 已出账月份由账单页补齐分时
- `yearly_usage`
  - 由 `monthly_usage` 汇总生成

数据库按主键 upsert：

- `daily_usage`: `(user_id, date)`
- `monthly_usage`: `(user_id, month)`
- `yearly_usage`: `(user_id, year)`

## 快速部署

1. 克隆仓库

```bash
git clone https://github.com/ARC-MX/sgcc_electricity_new.git
cd sgcc_electricity_new
```

2. 复制环境变量模板

```bash
cp example.env .env
```

至少需要修改这些字段：

- `PHONE_NUMBER`
- `PASSWORD`
- `MQTT_HOST`

常用配置：

- `IGNORE_USER_ID`（可选，忽略指定用电户号）
- `DB_TYPE=SQLITE`
- `DB_NAME=homeassistant.db`
- `MQTT_HOST / MQTT_PORT`
- `MQTT_DISCOVERY_PREFIX`
- `MQTT_STATE_PREFIX`
- `RETRY_TIMES_LIMIT`
- `RETRY_WAIT_TIME_OFFSET_UNIT`
- `REPUBLISH_INTERVAL_MINUTES`
- `DAILY_USAGE_WINDOW_DAYS`
- `PUBLISH_TOU_DETAIL_SENSORS`
- `TRACE_RETENTION_DAYS`
- `DEBUG_FULL_PAGE_SCREENSHOT=true`
- `LOGIN_FALLBACK='qrcode'`
- `NOTIFIER=none|telegram`

如果 MQTT Broker 跑在宿主机上，`example.env` 默认值 `host.docker.internal` 直接可用。
如果 MQTT Broker 跑在其他容器或其他机器上，请改成对应主机名或 IP。

`DAILY_USAGE_WINDOW_DAYS` 只控制网页里抓最近 7 天还是 30 天，不是本地磁盘保留天数。
本地页面追踪文件默认只保留最近 `TRACE_RETENTION_DAYS` 天，避免 `data/pages` 无限增长。

3. 分时电价配置

配置文件：

```text
config/tou_price_config.json
```

4. 运行

默认 `docker-compose.yml` 面向部署：

- 镜像内置代码
- 只挂载 `data/` 和 `config/`
- 改 Python 代码后需要重新 build
- 改 `.env`、`config/` 或 `data/` 不需要重建镜像

```bash
docker compose up -d --build sgcc
docker compose logs -f sgcc
```

## GitHub 自动构建镜像

仓库推送到 GitHub 后，会通过 GitHub Actions 自动构建并发布到 GitHub Container Registry（GHCR）。

镜像地址格式：

```text
ghcr.io/<owner>/<repo>:latest
ghcr.io/<owner>/<repo>:sha-<commit>
ghcr.io/<owner>/<repo>:v1.0.0
```

拉取后只需要准备好 `.env`、`data/` 和 `config/`，然后直接运行：

```bash
docker compose up -d
```

默认构建仍然使用仓库里的 `Dockerfile`，镜像源保留为 `mirrors.tuna.tsinghua.edu.cn`。

## 本地开发与调试

开发模式使用 `docker-compose.dev.yml`：

- 挂载整个仓库到容器内 `/app`
- 改 Python 代码后只需要重启容器
- 只有在 `requirements.txt` 或 `Dockerfile` 变更时才需要重建镜像

启动开发模式：

```bash
docker compose -f docker-compose.dev.yml up -d --build sgcc
docker compose -f docker-compose.dev.yml logs -f sgcc
```

开发模式适合调试验证码、页面抓取和数据库逻辑；默认部署模式更适合长期运行。

## MQTT 接入 Home Assistant

程序通过 MQTT Discovery 发布实体。只要 `.env` 中 MQTT 配置正确，Home Assistant 中的 MQTT 集成会自动发现实体。

如果你暂时不接 Home Assistant，也可以只用 SQLite 和本地缓存验证抓取结果。

## 日用电图表

`sensor.daily_electricity_history_xxxx` 的属性里有最近 90 天真实日期数据，可直接用于图表：

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: 日用电量（真实日期）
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

## 数据库查看

```bash
.venv/bin/python -m scripts.show_db
```

容器内查看：

```bash
docker compose run --rm sgcc python3 -m scripts.show_db
```

直接查 SQLite：

```bash
sqlite3 data/homeassistant.db '.tables'
sqlite3 data/homeassistant.db 'select * from daily_usage order by date desc limit 10;'
```

## 运行期文件

```text
config/             静态配置，例如 tou_price_config.json
data/               运行数据，例如 homeassistant.db、sgcc_cache.json、sgcc_session.json、pages/
scripts/main.py     服务入口
scripts/data_fetcher.py
scripts/sensor_updater.py
scripts/captcha/    验证码求解与站点适配
scripts/support/    通知、追踪、会话、数据库、分时电价等支撑模块
tests/              测试
```

其中：

- `data/sgcc_cache.json`：最新业务数据缓存和抓取进度
- `data/sgcc_session.json`：登录 session/cookie
- `data/pages/`：页面快照和调试截图，默认自动清理旧文件

## 二维码登录与告警

当密码登录失败并回退到二维码登录时，程序会始终把二维码保存到本地：

- `data/login_qr_code.png`

如果你启用了通知器，还可以额外发送：

- 二维码登录提醒
- 数据停更告警

当前内置通知器：

- `NOTIFIER=none`
- `NOTIFIER=telegram`

## 说明

- 原始项目：<https://github.com/louisslee/sgcc_electricity>
