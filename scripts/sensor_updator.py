import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

import requests
from const import *


ROOT_DIR = Path(__file__).resolve().parent.parent


class SensorUpdator:
    FETCH_STAGES = ("none", "balance", "yearly", "monthly", "daily", "tou", "persist", "complete")

    TOU_SENSOR_CONFIG = {
        "valley_usage": (VALLEY_USAGE_SENSOR_NAME, "mdi:weather-night"),
        "flat_usage": (FLAT_USAGE_SENSOR_NAME, "mdi:chart-bell-curve"),
        "peak_usage": (PEAK_USAGE_SENSOR_NAME, "mdi:weather-sunset-up"),
        "tip_usage": (TIP_USAGE_SENSOR_NAME, "mdi:flash"),
    }

    def __init__(self):
        HASS_URL = os.getenv("HASS_URL")
        HASS_TOKEN = os.getenv("HASS_TOKEN")
        self.base_url = (HASS_URL or "").rstrip("/")
        self.token = HASS_TOKEN or ""
        self._init_balance_notify()

    def _init_balance_notify(self):
        push_type = os.getenv("PUSH_TYPE", "None").lower()
        if push_type == "telegram":
            from notify import TelegramBalanceNotify
            self.balance_notify = TelegramBalanceNotify()
        else:
            self.balance_notify = None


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
            self.update_balance(postfix, balance)
        if last_daily_usage is not None:
            self.update_last_daily_usage(postfix, last_daily_date, last_daily_usage)
        if yearly_usage is not None:
            self.update_yearly_data(postfix, yearly_usage, usage=True)
        if yearly_charge is not None:
            self.update_yearly_data(postfix, yearly_charge)
        if month_usage is not None:
            self.update_month_data(postfix, month_usage, usage=True)
        if month_charge is not None:
            self.update_month_data(postfix, month_charge)
        self.update_tou_data(postfix, last_daily_date, valley_usage, flat_usage, peak_usage, tip_usage)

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
                user_data = values.get("data", values) if isinstance(values, dict) else {}
                clean_values = {k: v for k, v in user_data.items() if k != 'timestamp'}
                if not clean_values:
                    continue
                self.update_one_userid(user_id, **clean_values, notify=False)
            return True
        except Exception as e:
            logging.error(f"Failed to republish data: {e}")
            return False

    def get_sensor_state(self, sensor_name):
        if not self.base_url or not self.token:
            return None
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self.token,
        }
        url = self.base_url + API_PATH + sensor_name
        try:
            response = requests.get(url, headers=headers, timeout=10)
            if response.status_code == 200:
                return response.json()
            return None
        except Exception as e:
            logging.warning(f"Failed to get sensor state for {sensor_name}: {e}")
            return None

    def should_update(self, sensor_name, new_state, check_attributes=None):
        current_state_obj = self.get_sensor_state(sensor_name)
        if not current_state_obj:
            return True

        # Check state
        try:
            current_state = current_state_obj.get('state')
            if current_state in ['unknown', 'unavailable', None]:
                return True

            curr_val = float(current_state)
            new_val = float(new_state)
            if abs(curr_val - new_val) > 0.001:
                return True
        except (ValueError, TypeError):
            # If we can't compare as floats, assume they are different
            return True

        # Check attributes if requested
        if check_attributes:
            curr_attrs = current_state_obj.get('attributes', {})
            for k, v in check_attributes.items():
                # Convert both to string for comparison to avoid type mismatches
                if str(curr_attrs.get(k)) != str(v):
                    return True

        return False

    def update_last_daily_usage(self, postfix: str, last_daily_date: str, sensorState: float):
        sensorName = DAILY_USAGE_SENSOR_NAME + postfix

        if not self.should_update(sensorName, sensorState, {"last_reset": last_daily_date}):
             logging.info(f"Skipping update for {sensorName}, state matches. last_reset: {last_daily_date}")
             return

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

        request_body = {
            "state": sensorState,
            "unique_id": sensorName,
            "attributes": {
                "last_reset": datetime.strptime(last_daily_date, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00+00:00"),
                "last_daily_date_fmt": last_daily_date_fmt,
                "unit_of_measurement": "kWh",
                "icon": "mdi:lightning-bolt",
                "device_class": "energy",
                "state_class": "measurement",
            },
        }

        self.send_url(sensorName, request_body)
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} kWh, last_daily_date{last_daily_date}")

    def update_tou_data(
        self,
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
            self._update_daily_segment_usage(sensor_prefix + postfix, icon, last_daily_date, value)

    def _update_daily_segment_usage(self, sensorName: str, icon: str, last_daily_date: str, sensorState: float):
        if not self.should_update(sensorName, sensorState, {"last_reset": last_daily_date}):
             logging.info(f"Skipping update for {sensorName}, state matches. last_reset: {last_daily_date}")
             return

        request_body = {
            "state": sensorState,
            "unique_id": sensorName,
            "attributes": {
                "last_reset": datetime.strptime(last_daily_date, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00+00:00"),
                "unit_of_measurement": "kWh",
                "icon": icon,
                "device_class": "energy",
                "state_class": "measurement",
            },
        }

        self.send_url(sensorName, request_body)
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} kWh")

    def update_balance(self, postfix: str, sensorState: float):
        sensorName = BALANCE_SENSOR_NAME + postfix

        # Balance updates normally have a volatile last_reset (current time),
        # but if the balance itself hasn't changed, we can skip updating.
        if not self.should_update(sensorName, sensorState):
             logging.info(f"Skipping update for {sensorName}, state matches.")
             return

        last_reset = datetime.now().strftime("%Y-%m-%d, %H:%M:%S")
        request_body = {
            "state": sensorState,
            "unique_id": sensorName,
            "attributes": {
                "last_reset": last_reset,
                "unit_of_measurement": "CNY",
                "icon": "mdi:cash",
                "device_class": "monetary",
                "state_class": "total",
            },
        }

        self.send_url(sensorName, request_body)
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} CNY")

    def update_month_data(self, postfix: str, sensorState: float, usage=False):
        sensorName = (
            MONTH_USAGE_SENSOR_NAME + postfix
            if usage
            else MONTH_CHARGE_SENSOR_NAME + postfix
        )
        current_date = datetime.now()
        first_day_of_current_month = current_date.replace(day=1)
        last_day_of_previous_month = first_day_of_current_month - timedelta(days=1)
        last_reset = last_day_of_previous_month.strftime("%Y-%m")

        if not self.should_update(sensorName, sensorState, {"last_reset": last_reset}):
             logging.info(f"Skipping update for {sensorName}, state matches.")
             return

        request_body = {
            "state": sensorState,
            "unique_id": sensorName,
            "attributes": {
                "last_reset": last_reset,
                "unit_of_measurement": "kWh" if usage else "CNY",
                "icon": "mdi:lightning-bolt" if usage else "mdi:cash",
                "device_class": "energy" if usage else "monetary",
                "state_class": "measurement",
            },
        }

        self.send_url(sensorName, request_body)
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} {'kWh' if usage else 'CNY'}")

    def update_yearly_data(self, postfix: str, sensorState: float, usage=False):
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

        if not self.should_update(sensorName, sensorState, {"last_reset": last_reset}):
             logging.info(f"Skipping update for {sensorName}, state matches.")
             return

        request_body = {
            "state": sensorState,
            "unique_id": sensorName,
            "attributes": {
                "last_reset": last_reset,
                "unit_of_measurement": "kWh" if usage else "CNY",
                "icon": "mdi:lightning-bolt" if usage else "mdi:cash",
                "device_class": "energy" if usage else "monetary",
                "state_class": "total_increasing",
            },
        }
        self.send_url(sensorName, request_body)
        logging.info(f"Homeassistant sensor {sensorName} state updated: {sensorState} {'kWh' if usage else 'CNY'}")

    def send_url(self, sensorName, request_body):
        if not self.base_url or not self.token:
            logging.info("HASS_URL or HASS_TOKEN is missing, skip publishing sensor %s", sensorName)
            return
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self.token,
        }
        url = self.base_url + API_PATH + sensorName  # /api/states/<entity_id>
        try:
            response = requests.post(url, verify=False, json=request_body, headers=headers)
            logging.debug(
                f"Homeassistant REST API invoke, POST on {url}. request_body： {request_body} response[{response.status_code}]: {response.content}"
            )
        except Exception as e:
            logging.error(f"Homeassistant REST API invoke failed, reason is {e}.")
