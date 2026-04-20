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
| `sensor.total_electricity_usage_xxxx` | 总累计用电量，单位 kWh，按 `monthly_usage` 全历史汇总，适合 Energy Dashboard |
| `sensor.total_electricity_charge_xxxx` | 总累计电费，单位元，按 `monthly_usage` 全历史汇总 |
| `sensor.yearly_electricity_usage_xxxx` | 本年累计用电量，单位 kWh |
| `sensor.yearly_electricity_charge_xxxx` | 本年累计电费，单位元 |
| `sensor.month_electricity_usage_xxxx` | 本月累计用电量，单位 kWh |
| `sensor.month_electricity_charge_xxxx` | 本月累计电费，单位元 |
| `sensor.last_valley_electricity_usage_xxxx` | 最新一天谷段用电量 |
| `sensor.last_flat_electricity_usage_xxxx` | 最新一天平段用电量 |
| `sensor.last_peak_electricity_usage_xxxx` | 最新一天峰段用电量 |
| `sensor.last_tip_electricity_usage_xxxx` | 最新一天尖段用电量 |
| `sensor.month_valley_electricity_usage_xxxx` | 本月累计谷段用电量 |
| `sensor.month_flat_electricity_usage_xxxx` | 本月累计平段用电量 |
| `sensor.month_peak_electricity_usage_xxxx` | 本月累计峰段用电量 |
| `sensor.month_tip_electricity_usage_xxxx` | 本月累计尖段用电量 |
| `sensor.yearly_valley_electricity_usage_xxxx` | 本年累计谷段用电量 |
| `sensor.yearly_flat_electricity_usage_xxxx` | 本年累计平段用电量 |
| `sensor.yearly_peak_electricity_usage_xxxx` | 本年累计峰段用电量 |
| `sensor.yearly_tip_electricity_usage_xxxx` | 本年累计尖段用电量 |

SQLite 数据库位于 `data/homeassistant.db`，当前固定三张表：

- `daily_usage`
- `monthly_usage`
- `yearly_usage`

## 自动抓取与计算逻辑

项目现在只保留自动抓取链路，不再包含手工导入或历史回填逻辑。

每天的正常抓取分成两条来源：

1. `electricityCharge`
- 余额
- 本年累计用电量/电费
- 本年各月总用电量/电费
- 最近 7/30 天总用电量
- 最新一天谷平峰尖
- 最新一天电费按 `config/tou_price_config.json` 计算

2. `electricitySummary` / `totalbill`
- 自动抓账单月的月分时电量
- 已出账月份的月分时抓到后写入 `monthly_usage`
- `yearly_usage` 不单独抓页面，直接由 `monthly_usage` 按年汇总写入

所以时机上是：

- `daily_usage`
  - 每天抓
  - 最新一天分时和日电费每天更新
  - 最近 7/30 天总用电量每天补齐，旧日期已有分时时不会被 0 覆盖

- `monthly_usage`
  - 每天抓当前年各月总用电量/电费
  - 当前月行会再由 `daily_usage` 实时汇总覆盖，保证当前月总量、电费、谷平峰尖都是当前累计
  - 已出账月份再由账单页补齐或覆盖该月分时与账单值
  - 不要求“月初某一天必须跑到”，错过后下一次运行会继续补

- `yearly_usage`
  - 最终统一由 `monthly_usage` 汇总
  - 当前年会包含当前月那条由 `daily_usage` 汇总出来的实时月数据
  - 已出账月份到账单页补齐后，年表会自动重新汇总
  - 不要求“年初某一天必须跑到”，错过后下一次运行会继续汇总

Home Assistant 侧的发布口径是“当前”：

- `sensor.last_*`
  - 最新可抓到的一天
- `sensor.month_*`
  - 本月累计，直接由 `daily_usage` 汇总
- `sensor.yearly_*`
  - 本年累计；其中分时传感器也直接由 `daily_usage` 汇总

数据库保留的是历史数据加当前数据：

- `daily_usage`
  - 历史每天 + 当前已抓到的天
- `monthly_usage`
  - 历史月份 + 当前月实时累计
- `yearly_usage`
  - 历史年份 + 当前年份

数据库是按主键 upsert 的：

- `daily_usage`: `(user_id, date)`
- `monthly_usage`: `(user_id, month)`
- `yearly_usage`: `(user_id, year)`

所以如果程序错过了某次运行，后面再跑会自动补写；如果数据库里已有同周期数据，则更新总量、电费，并保留或刷新已有分时值，不会重复插入。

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
- `DEBUG_FULL_PAGE_SCREENSHOT=true`：仅在需要深度排障时开启整页截图，默认只保存普通视口截图
- `LOGIN_FALLBACK='qrcode'`：密码登录失败时回退到二维码登录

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
