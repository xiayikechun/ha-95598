# 国家电网电量抓取

这个项目通过 Selenium 登录国家电网 `95598` 网站，抓取余额、年/月/日用电量、最新日电费和谷平峰尖分时数据，并提供三类落地能力：

1. 通过 MQTT Discovery 发布 Home Assistant 实体
2. 将历史数据写入 SQLite
3. 将最新抓取结果缓存到本地，支持恢复和断点继续

当前运行形态是独立 Docker 服务，不是 Home Assistant Add-on。

## 功能

Home Assistant 中会创建这些实体：

| 实体 entity_id | 说明 |
| --- | --- |
| `sensor.electricity_charge_balance_xxxx` | 电费余额/应交金额，单位元 |
| `sensor.last_electricity_usage_xxxx` | 最新一天用电量，单位 kWh |
| `sensor.last_electricity_charge_xxxx` | 最新一天电费，单位元 |
| `sensor.yearly_electricity_usage_xxxx` | 本年累计用电量，单位 kWh |
| `sensor.yearly_electricity_charge_xxxx` | 本年累计电费，单位元 |
| `sensor.month_electricity_usage_xxxx` | 最新月用电量，单位 kWh |
| `sensor.month_electricity_charge_xxxx` | 最新月电费，单位元 |
| `sensor.last_valley_electricity_usage_xxxx` | 最新一天谷段用电量 |
| `sensor.last_flat_electricity_usage_xxxx` | 最新一天平段用电量 |
| `sensor.last_peak_electricity_usage_xxxx` | 最新一天峰段用电量 |
| `sensor.last_tip_electricity_usage_xxxx` | 最新一天尖段用电量 |

SQLite 数据库位于 `data/homeassistant.db`，当前固定三张表：

- `daily_usage`
- `monthly_usage`
- `yearly_usage`

## 适用范围

- 适用于国家电网覆盖地区，不适用于南方电网
- 适合 Docker 独立部署，再通过 MQTT 接入 Home Assistant

## 安装

1. 克隆仓库

```bash
git clone https://github.com/ARC-MX/sgcc_electricity_new.git
cd sgcc_electricity_new
```

2. 复制环境变量模板

```bash
cp example.env .env
vim .env
```

至少需要修改这些字段：

- `PHONE_NUMBER`
- `PASSWORD`
- `MQTT_HOST`
- `TG_BOT_TOKEN` / `TG_CHAT_ID`（如果要 Telegram 通知）

常用配置：

- `DB_TYPE=SQLITE`：启用 SQLite 落库
- `DB_NAME=homeassistant.db`：数据库文件名，实际位于 `data/`
- `MQTT_HOST / MQTT_PORT`：MQTT broker 地址
- `MQTT_DISCOVERY_PREFIX`：Home Assistant discovery 前缀，默认 `homeassistant`
- `MQTT_STATE_PREFIX`：状态 topic 前缀，默认 `sgcc_electricity`
- `RETRY_TIMES_LIMIT`：登录图像验证码最大尝试次数
- `RETRY_WAIT_TIME_OFFSET_UNIT`：页面操作基础等待秒数
- `LOGIN_FALLBACK='qrcode'`：密码登录失败时回退到二维码登录
- `BACKFILL_START_YEAR / BACKFILL_END_YEAR`：一次性历史回填时限制年份范围

3. 分时电价配置

电价配置文件固定在：

```text
config/tou_price_config.json
```

4. 运行

当前 `docker-compose.yml` 采用开发优先模式：

- `.:/workspace`
- 容器工作目录：`/workspace/scripts`

改完 Python 代码后可直接重启；如果改了 `requirements.txt` 或 `Dockerfile-for-github-action`，需要重新 build。

```bash
docker-compose up -d --build
docker-compose logs -f sgcc
```

## MQTT 接入 Home Assistant

程序通过 MQTT Discovery 发布实体。只要 `.env` 中的 MQTT 配置正确，Home Assistant 里的 MQTT 集成会自动发现实体。

建议确认：

- MQTT broker 已启动
- Home Assistant 已配置 MQTT 集成
- `.env` 中 `MQTT_HOST` 指向 broker

## 数据库查看方法

直接查看当前数据库、缓存和电价配置：

```bash
.venv/bin/python scripts/show_db.py
```

如果走容器，也可以：

```bash
docker-compose run --rm sgcc python3 show_db.py
```

如果你想直接查 SQLite 原始表，也可以：

```bash
sqlite3 data/homeassistant.db '.tables'
sqlite3 data/homeassistant.db 'select * from daily_usage order by date desc limit 10;'
```

## 历史数据抓取方法

如果你想一次性补抓历史日/月/年数据并写入 SQLite，可以单独执行：

```bash
docker-compose run --rm sgcc python3 backfill_history.py
```

可选限制年份范围：

- `BACKFILL_START_YEAR`
- `BACKFILL_END_YEAR`

说明：

- 月/年历史回填按年份抓取
- 日历史回填是 best effort，会尽量抓最近可见的日视图，并在页面支持时向前翻最近约 3 个月
- 回填进度会记录在 `data/sgcc_cache.json`

## 运行期文件

```text
config/   静态配置，例如 tou_price_config.json
data/     运行数据，例如 homeassistant.db、sgcc_cache.json、sgcc_session.json、pages/
scripts/  业务代码
tests/    测试
```

其中：

- `data/sgcc_cache.json`：最新业务数据缓存和抓取进度
- `data/sgcc_session.json`：登录 session/cookie
- `data/pages/`：页面快照和调试截图

## 通知

余额提醒和二维码登录提醒统一通过 Telegram 发送。

需要在 `.env` 中配置：

- `PUSH_TYPE=TELEGRAM`
- `TG_BOT_TOKEN`
- `TG_CHAT_ID`

## 说明

- 当前作者仓库：<https://github.com/ARC-MX/sgcc_electricity_new>
- 原始项目：<https://github.com/louisslee/sgcc_electricity>
