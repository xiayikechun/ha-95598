import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

import paho.mqtt.client as mqtt
from const import *


ROOT_DIR = Path(__file__).resolve().parent.parent


class SensorUpdator:
    FETCH_STAGES = ("none", "balance", "yearly", "monthly", "daily", "tou", "persist", "complete")

    TOU_SENSOR_CONFIG = {
        "valley_usage": (VALLEY_USAGE_SENSOR_NAME, "mdi:weather-night"),
        "flat_usage": (FLAT_USAGE_SENSOR_NAME, "mdi:weather-sunset-up"),
        "peak_usage": (PEAK_USAGE_SENSOR_NAME, "mdi:chart-bell-curve"),
        "tip_usage": (TIP_USAGE_SENSOR_NAME, "mdi:chart-bell-curve-cumulative"),
    }

    def __init__(self):
        self.mqtt_host = os.getenv("MQTT_HOST", "").strip()
        self.mqtt_port = int(os.getenv("MQTT_PORT", 1883))
        self.mqtt_username = os.getenv("MQTT_USERNAME", "").strip()
        self.mqtt_password = os.getenv("MQTT_PASSWORD", "").strip()
        self.mqtt_client_id = os.getenv("MQTT_CLIENT_ID", "sgcc_electricity")
        self.discovery_prefix = os.getenv("MQTT_DISCOVERY_PREFIX", "homeassistant").strip("/") or "homeassistant"
        self.state_prefix = os.getenv("MQTT_STATE_PREFIX", "sgcc_electricity").strip("/") or "sgcc_electricity"
        self.mqtt_qos = int(os.getenv("MQTT_QOS", 1))
        self.mqtt_retain = os.getenv("MQTT_RETAIN", "true").lower() == "true"
        self._mqtt_client = None
        self._mqtt_connected = False
        self._init_balance_notify()

    def _init_balance_notify(self):
        push_type = os.getenv("PUSH_TYPE", "None").lower()
        if push_type == "telegram":
            from notify import TelegramBalanceNotify
            self.balance_notify = TelegramBalanceNotify()
        else:
            self.balance_notify = None

    def _device_payload(self, user_id: str):
        return {
            "identifiers": [f"sgcc_{user_id}"],
            "name": f"SGCC {user_id[-4:]}",
            "manufacturer": "State Grid Scraper",
            "model": "sgcc_electricity_new",
        }

    def _mqtt_enabled(self) -> bool:
        return bool(self.mqtt_host)

    def _ensure_mqtt_client(self):
        if not self._mqtt_enabled():
            logging.info("MQTT_HOST is missing, skip MQTT publishing.")
            return None

        if self._mqtt_client is None:
            client = mqtt.Client(client_id=self.mqtt_client_id)
            if self.mqtt_username:
                client.username_pw_set(self.mqtt_username, self.mqtt_password or None)
            client.connect(self.mqtt_host, self.mqtt_port, keepalive=60)
            client.loop_start()
            self._mqtt_client = client
            self._mqtt_connected = True
            logging.info("Connected to MQTT broker %s:%s", self.mqtt_host, self.mqtt_port)

        return self._mqtt_client

    def _publish_mqtt(self, topic: str, payload, retain: bool = None):
        client = self._ensure_mqtt_client()
        if client is None:
            return
        if retain is None:
            retain = self.mqtt_retain
        if not isinstance(payload, str):
            payload = json.dumps(payload, ensure_ascii=False)
        message = client.publish(topic, payload=payload, qos=self.mqtt_qos, retain=retain)
        message.wait_for_publish()

    def _sensor_object_id(self, sensor_name: str) -> str:
        return sensor_name.replace(".", "_")

    def _state_topic(self, sensor_name: str) -> str:
        return f"{self.state_prefix}/{self._sensor_object_id(sensor_name)}/state"

    def _discovery_topic(self, sensor_name: str) -> str:
        return f"{self.discovery_prefix}/sensor/{self._sensor_object_id(sensor_name)}/config"

    def _publish_discovery(self, sensor_name: str, user_id: str, device_class: str, unit: str, icon: str, state_class: str):
        payload = {
            "name": sensor_name,
            "unique_id": sensor_name,
            "state_topic": self._state_topic(sensor_name),
            "json_attributes_topic": self._state_topic(sensor_name),
            "value_template": "{{ value_json.state }}",
            "device": self._device_payload(user_id),
            "icon": icon,
            "state_class": state_class,
        }
        if unit:
            payload["unit_of_measurement"] = unit
        if device_class:
            payload["device_class"] = device_class
        self._publish_mqtt(self._discovery_topic(sensor_name), payload, retain=True)

    def _publish_sensor_state(
        self,
        sensor_name: str,
        user_id: str,
        state,
        *,
        unit: str,
        icon: str,
        device_class: str,
        state_class: str,
        extra_attributes: dict | None = None,
    ):
        if state is None:
            return
        self._publish_discovery(sensor_name, user_id, device_class, unit, icon, state_class)
        payload = {"state": state}
        if extra_attributes:
            payload.update(extra_attributes)
        self._publish_mqtt(self._state_topic(sensor_name), payload)


    def update_one_userid(
        self,
        user_id: str,
        balance: float,
        last_daily_date: str,
        last_daily_usage: float,
        yearly_charge: float,
        yearly_usage: float,
        month_charge: float,
        month_usage: float,
        last_daily_charge: float = None,
        valley_usage: float = None,
        flat_usage: float = None,
        peak_usage: float = None,
        tip_usage: float = None,
        notify=True,
    ):
        self._save_to_cache(
            user_id,
            balance,
            last_daily_date,
            last_daily_usage,
            last_daily_charge,
            yearly_charge,
            yearly_usage,
            month_charge,
            month_usage,
            valley_usage,
            flat_usage,
            peak_usage,
            tip_usage,
        )
        postfix = f"_{user_id[-4:]}"
        if balance is not None:
            if notify and self.balance_notify is not None:
                self.balance_notify(user_id, balance)
            self.update_balance(user_id, postfix, balance)
        if last_daily_usage is not None:
            self.update_last_daily_usage(user_id, postfix, last_daily_date, last_daily_usage)
        if last_daily_charge is not None:
            self.update_last_daily_charge(user_id, postfix, last_daily_date, last_daily_charge)
        if yearly_usage is not None:
            self.update_yearly_data(user_id, postfix, yearly_usage, usage=True)
        if yearly_charge is not None:
            self.update_yearly_data(user_id, postfix, yearly_charge)
        if month_usage is not None:
            self.update_month_data(user_id, postfix, month_usage, usage=True)
        if month_charge is not None:
            self.update_month_data(user_id, postfix, month_charge)
        self.update_tou_data(user_id, postfix, last_daily_date, valley_usage, flat_usage, peak_usage, tip_usage)

        logging.info(f"User {user_id} state-refresh task run successfully!")

    def _get_cache_file(self):
        return str(ROOT_DIR / 'data' / 'sgcc_cache.json')

    def _load_cache(self):
        cache_file = self._get_cache_file()
        if not os.path.exists(cache_file):
            return {}
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logging.warning(f"Failed to load cache file: {e}")
            return {}

    def _save_cache(self, data):
        cache_file = self._get_cache_file()
        abs_cache_file = os.path.abspath(cache_file)
        try:
            Path(cache_file).parent.mkdir(parents=True, exist_ok=True)
            temp_path = Path(cache_file).with_suffix(".tmp")
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(temp_path, cache_file)
            logging.debug(f"Saved data to cache file: {abs_cache_file}")
        except Exception as e:
            logging.error(f"Failed to save cache file {abs_cache_file}: {e}")

    def _ensure_user_cache_shape(self, data, user_id):
        entry = data.get(user_id)
        if not isinstance(entry, dict):
            entry = {}
            data[user_id] = entry

        entry.setdefault("data", {})
        entry.setdefault("progress", {})
        entry.setdefault("history_backfill", {})
        entry["progress"].setdefault("stage", "none")
        return entry

    def update_progress(self, user_id: str, **progress_fields):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        entry["progress"].update(progress_fields)
        entry["progress"]["updated_at"] = datetime.now().isoformat()
        self._save_cache(data)

    def update_progress_stage(self, user_id: str, stage: str, fetch_date: str = None):
        if stage not in self.FETCH_STAGES:
            raise ValueError(f"Unsupported fetch stage: {stage}")
        fields = {"stage": stage}
        if fetch_date is not None:
            fields["fetch_date"] = fetch_date
        self.update_progress(user_id, **fields)

    def get_progress(self, user_id: str):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        return entry.get("progress", {})

    def update_history_backfill(self, user_id: str, **fields):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        entry["history_backfill"].update(fields)
        entry["history_backfill"]["updated_at"] = datetime.now().isoformat()
        self._save_cache(data)

    def get_history_backfill(self, user_id: str):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        history = entry.get("history_backfill", {})
        history.setdefault("completed_years", [])
        history.setdefault("daily_backfill_done", False)
        return history

    def save_partial_data(self, user_id: str, **fields):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        current = entry.get("data", {})
        current.update(fields)
        current["timestamp"] = datetime.now().isoformat()
        entry["data"] = current
        self._save_cache(data)

    def get_cached_user_data(self, user_id: str):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        return entry.get("data", {})

    def is_progress_complete(self, progress: dict) -> bool:
        return isinstance(progress, dict) and progress.get("stage") == "complete"

    def should_skip_startup_fetch(self) -> bool:
        data = self._load_cache()
        if not data:
            logging.info("Startup fetch cannot be skipped because cache is empty.")
            return False

        today = datetime.now().strftime("%Y-%m-%d")
        has_user_data = False
        for user_id, entry in data.items():
            if not isinstance(entry, dict):
                logging.info("Startup fetch cannot be skipped because cache entry for %s is invalid.", user_id)
                return False

            user_data = entry.get("data", {})
            progress = entry.get("progress", {})
            if not user_data:
                logging.info("Startup fetch cannot be skipped because cache entry for %s has no data.", user_id)
                return False

            has_user_data = True
            if progress.get("fetch_date") != today:
                logging.info(
                    "Startup fetch cannot be skipped because cache entry for %s is stale: fetch_date=%s today=%s",
                    user_id,
                    progress.get("fetch_date"),
                    today,
                )
                return False

            if not self.is_progress_complete(progress):
                logging.info(
                    "Startup fetch cannot be skipped because cache entry for %s is incomplete: progress=%s",
                    user_id,
                    progress,
                )
                return False

        if not has_user_data:
            logging.info("Startup fetch cannot be skipped because cache has no user data.")
            return False
        return True

    def _save_to_cache(
        self,
        user_id,
        balance,
        last_daily_date,
        last_daily_usage,
        last_daily_charge,
        yearly_charge,
        yearly_usage,
        month_charge,
        month_usage,
        valley_usage,
        flat_usage,
        peak_usage,
        tip_usage,
    ):
        data = self._load_cache()
        entry = self._ensure_user_cache_shape(data, user_id)
        entry["data"] = {
            "balance": balance,
            "last_daily_date": last_daily_date,
            "last_daily_usage": last_daily_usage,
            "last_daily_charge": last_daily_charge,
            "yearly_charge": yearly_charge,
            "yearly_usage": yearly_usage,
            "month_charge": month_charge,
            "month_usage": month_usage,
            "valley_usage": valley_usage,
            "flat_usage": flat_usage,
            "peak_usage": peak_usage,
            "tip_usage": tip_usage,
            "timestamp": datetime.now().isoformat()
        }
        self._save_cache(data)

    def republish(self):
        cache_file = self._get_cache_file()
        abs_cache_file = os.path.abspath(cache_file)
        if not os.path.exists(cache_file):
            logging.info(f"No cache file found at {abs_cache_file}, skipping republish.")
            return False

        try:
            data = self._load_cache()
            logging.info("Loaded cache file %s with %s user entries.", cache_file, len(data))
        except Exception as e:
            logging.error(f"Failed to load cache file {abs_cache_file}: {e}")
            return False

        try:
            for user_id, values in data.items():
                logging.info("Republishing cached data for user %s", user_id)
                if not isinstance(values, dict):
                    logging.warning("Skip invalid cache entry for user %s: %r", user_id, values)
                    continue
                user_data = values.get("data", {})
                clean_values = {k: v for k, v in user_data.items() if k != 'timestamp'}
                if not clean_values:
                    continue
                self.update_one_userid(user_id, **clean_values, notify=False)
            return True
        except Exception as e:
            logging.error(f"Failed to republish data: {e}")
            return False

    def update_last_daily_usage(self, user_id: str, postfix: str, last_daily_date: str, sensorState: float):
        sensorName = DAILY_USAGE_SENSOR_NAME + postfix

        try:
            dt = datetime.strptime(last_daily_date, "%Y-%m-%d").date()
            today = datetime.now().date()
            diff = (today - dt).days
            if diff == 0:
                last_daily_date_fmt = "今天"
            elif diff == 1:
                last_daily_date_fmt = "昨天"
            elif diff == 2:
                last_daily_date_fmt = "前天"
            else:
                last_daily_date_fmt = dt.strftime("%m/%d")
        except Exception:
            last_daily_date_fmt = last_daily_date

        self._publish_sensor_state(
            sensorName,
            user_id,
            sensorState,
            unit="kWh",
            icon="mdi:lightning-bolt",
            device_class="energy",
            state_class="measurement",
            extra_attributes={
                "last_reset": datetime.strptime(last_daily_date, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00+00:00"),
                "last_daily_date_fmt": last_daily_date_fmt,
            },
        )
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} kWh, last_daily_date{last_daily_date}")

    def update_last_daily_charge(self, user_id: str, postfix: str, last_daily_date: str, sensorState: float):
        sensorName = DAILY_CHARGE_SENSOR_NAME + postfix
        self._publish_sensor_state(
            sensorName,
            user_id,
            sensorState,
            unit="CNY",
            icon="mdi:cash",
            device_class="monetary",
            state_class="measurement",
            extra_attributes={
                "last_reset": datetime.strptime(last_daily_date, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00+00:00"),
            },
        )
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} CNY, last_daily_date{last_daily_date}")

    def update_tou_data(
        self,
        user_id: str,
        postfix: str,
        last_daily_date: str,
        valley_usage: float,
        flat_usage: float,
        peak_usage: float,
        tip_usage: float,
    ):
        if last_daily_date is None:
            return

        tou_values = {
            "valley_usage": valley_usage,
            "flat_usage": flat_usage,
            "peak_usage": peak_usage,
            "tip_usage": tip_usage,
        }
        for key, value in tou_values.items():
            if value is None:
                continue
            sensor_prefix, icon = self.TOU_SENSOR_CONFIG[key]
            self._update_daily_segment_usage(user_id, sensor_prefix + postfix, icon, last_daily_date, value)

    def _update_daily_segment_usage(self, user_id: str, sensorName: str, icon: str, last_daily_date: str, sensorState: float):
        self._publish_sensor_state(
            sensorName,
            user_id,
            sensorState,
            unit="kWh",
            icon=icon,
            device_class="energy",
            state_class="measurement",
            extra_attributes={
                "last_reset": datetime.strptime(last_daily_date, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00+00:00"),
            },
        )
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} kWh")

    def update_balance(self, user_id: str, postfix: str, sensorState: float):
        sensorName = BALANCE_SENSOR_NAME + postfix

        last_reset = datetime.now().strftime("%Y-%m-%d, %H:%M:%S")
        self._publish_sensor_state(
            sensorName,
            user_id,
            sensorState,
            unit="CNY",
            icon="mdi:cash-100",
            device_class="monetary",
            state_class="total",
            extra_attributes={"last_reset": last_reset},
        )
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} CNY")

    def update_month_data(self, user_id: str, postfix: str, sensorState: float, usage=False):
        sensorName = (
            MONTH_USAGE_SENSOR_NAME + postfix
            if usage
            else MONTH_CHARGE_SENSOR_NAME + postfix
        )
        current_date = datetime.now()
        first_day_of_current_month = current_date.replace(day=1)
        last_day_of_previous_month = first_day_of_current_month - timedelta(days=1)
        last_reset = last_day_of_previous_month.strftime("%Y-%m")
        self._publish_sensor_state(
            sensorName,
            user_id,
            sensorState,
            unit="kWh" if usage else "CNY",
            icon="mdi:lightning-bolt" if usage else "mdi:cash",
            device_class="energy" if usage else "monetary",
            state_class="measurement",
            extra_attributes={"last_reset": last_reset},
        )
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} {'kWh' if usage else 'CNY'}")

    def update_yearly_data(self, user_id: str, postfix: str, sensorState: float, usage=False):
        sensorName = (
            YEARLY_USAGE_SENSOR_NAME + postfix
            if usage
            else YEARLY_CHARGE_SENSOR_NAME + postfix
        )
        if datetime.now().month == 1:
            last_year = datetime.now().year -1
            last_reset = datetime.now().replace(year=last_year).strftime("%Y")
        else:
            last_reset = datetime.now().strftime("%Y")
        self._publish_sensor_state(
            sensorName,
            user_id,
            sensorState,
            unit="kWh" if usage else "CNY",
            icon="mdi:lightning-bolt" if usage else "mdi:cash",
            device_class="energy" if usage else "monetary",
            state_class="total_increasing",
            extra_attributes={"last_reset": last_reset},
        )
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} {'kWh' if usage else 'CNY'}")
