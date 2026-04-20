import logging
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


ROOT_DIR = Path(__file__).resolve().parent.parent
LOCAL_DATA_DIR = ROOT_DIR / "data"
LEGACY_MONTH_PATTERN = re.compile(
    r"^(?P<start>\d{4}-\d{2}-\d{2})(?: 00:00:00)?-(?P<end>\d{4}-\d{2}-\d{2})(?: 00:00:00)?(?P<field>usage|charge)$"
)


class SqliteDB:
    DAILY_TABLE = "daily_usage"
    MONTHLY_TABLE = "monthly_usage"
    YEARLY_TABLE = "yearly_usage"

    def __init__(self) -> None:
        self.connect: Optional[sqlite3.Connection] = None
        self.user_id: Optional[str] = None
        self.db_path = self._resolve_db_path()

    def _resolve_db_path(self) -> Path:
        db_name = os.getenv("DB_NAME", "homeassistant.db")
        db_path = Path(db_name)
        if db_path.is_absolute():
            return db_path
        return LOCAL_DATA_DIR / db_path.name

    def connect_user_db(self, user_id: Any) -> bool:
        try:
            self.user_id = self._normalize_user_id(user_id)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.connect = sqlite3.connect(self.db_path)
            self._create_schema()
            self._migrate_legacy_tables(self.user_id)
            logging.info("SQLite database ready at %s for user %s", self.db_path, self.user_id)
            return True
        except (sqlite3.Error, ValueError) as exc:
            logging.error("Failed to prepare sqlite database: %s", exc)
            return False

    def _normalize_user_id(self, user_id: Any) -> str:
        value = str(user_id).strip()
        if not value:
            raise ValueError("user_id can not be empty")
        return value

    def _create_schema(self) -> None:
        assert self.connect is not None
        self.connect.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {self.DAILY_TABLE} (
                user_id TEXT NOT NULL,
                date TEXT NOT NULL,
                total_usage REAL NOT NULL,
                total_charge REAL,
                valley_usage REAL NOT NULL DEFAULT 0,
                flat_usage REAL NOT NULL DEFAULT 0,
                peak_usage REAL NOT NULL DEFAULT 0,
                tip_usage REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, date)
            )
            """
        )
        self.connect.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {self.MONTHLY_TABLE} (
                user_id TEXT NOT NULL,
                month TEXT NOT NULL,
                total_usage REAL NOT NULL,
                total_charge REAL,
                valley_usage REAL NOT NULL DEFAULT 0,
                flat_usage REAL NOT NULL DEFAULT 0,
                peak_usage REAL NOT NULL DEFAULT 0,
                tip_usage REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, month)
            )
            """
        )
        self.connect.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {self.YEARLY_TABLE} (
                user_id TEXT NOT NULL,
                year TEXT NOT NULL,
                total_usage REAL NOT NULL,
                total_charge REAL,
                valley_usage REAL NOT NULL DEFAULT 0,
                flat_usage REAL NOT NULL DEFAULT 0,
                peak_usage REAL NOT NULL DEFAULT 0,
                tip_usage REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, year)
            )
            """
        )
        self.connect.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{self.DAILY_TABLE}_user_date ON {self.DAILY_TABLE}(user_id, date)"
        )
        self.connect.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{self.MONTHLY_TABLE}_user_month ON {self.MONTHLY_TABLE}(user_id, month)"
        )
        self.connect.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{self.YEARLY_TABLE}_user_year ON {self.YEARLY_TABLE}(user_id, year)"
        )
        self.connect.commit()

    def insert_daily_data(self, data: dict) -> bool:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return False

        try:
            date = str(data["date"]).strip()
            total_usage = float(data["total_usage"])
            total_charge = self._safe_float(data.get("total_charge"), default=None)
            valley_usage = self._safe_float(data.get("valley_usage"), default=0.0)
            flat_usage = self._safe_float(data.get("flat_usage"), default=0.0)
            peak_usage = self._safe_float(data.get("peak_usage"), default=0.0)
            tip_usage = self._safe_float(data.get("tip_usage"), default=0.0)
            self.connect.execute(
                f"""
                INSERT INTO {self.DAILY_TABLE} (
                    user_id, date, total_usage, total_charge,
                    valley_usage, flat_usage, peak_usage, tip_usage
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, date) DO UPDATE SET
                    total_usage = excluded.total_usage,
                    total_charge = COALESCE(excluded.total_charge, {self.DAILY_TABLE}.total_charge),
                    valley_usage = COALESCE(excluded.valley_usage, {self.DAILY_TABLE}.valley_usage),
                    flat_usage = COALESCE(excluded.flat_usage, {self.DAILY_TABLE}.flat_usage),
                    peak_usage = COALESCE(excluded.peak_usage, {self.DAILY_TABLE}.peak_usage),
                    tip_usage = COALESCE(excluded.tip_usage, {self.DAILY_TABLE}.tip_usage),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    self.user_id,
                    date,
                    total_usage,
                    total_charge,
                    valley_usage,
                    flat_usage,
                    peak_usage,
                    tip_usage,
                ),
            )
            self.connect.commit()
            return True
        except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            logging.error("Failed to insert daily data: %s", exc)
            return False

    def insert_monthly_data(self, data: dict) -> bool:
        return self._upsert_period_data(self.MONTHLY_TABLE, "month", data)

    def insert_yearly_data(self, data: dict) -> bool:
        return self._upsert_period_data(self.YEARLY_TABLE, "year", data)

    def get_month_total_usage_before(self, date_text: str) -> float:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return 0.0

        month = str(date_text).strip()[:7]
        cursor = self.connect.cursor()
        try:
            cursor.execute(
                f"""
                SELECT COALESCE(SUM(total_usage), 0)
                FROM {self.DAILY_TABLE}
                WHERE user_id = ?
                  AND substr(date, 1, 7) = ?
                  AND date < ?
                """,
                (self.user_id, month, date_text),
            )
            result = cursor.fetchone()
            return float(result[0] or 0.0)
        finally:
            cursor.close()

    def get_period_tou_values(self, table_name: str, period_key: str, period_value: str) -> dict[str, float]:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return {}

        cursor = self.connect.cursor()
        try:
            cursor.execute(
                f"""
                SELECT valley_usage, flat_usage, peak_usage, tip_usage
                FROM {table_name}
                WHERE user_id = ? AND {period_key} = ?
                """,
                (self.user_id, str(period_value).strip()),
            )
            row = cursor.fetchone()
            if row is None:
                return {}
            return {
                "valley_usage": float(row[0] or 0.0),
                "flat_usage": float(row[1] or 0.0),
                "peak_usage": float(row[2] or 0.0),
                "tip_usage": float(row[3] or 0.0),
            }
        finally:
            cursor.close()

    def get_daily_tou_values(self, date_text: str) -> dict[str, float]:
        return self.get_period_tou_values(self.DAILY_TABLE, "date", date_text)

    def get_period_row(self, table_name: str, period_key: str, period_value: str) -> dict[str, Optional[float]] | None:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return None

        cursor = self.connect.cursor()
        try:
            cursor.execute(
                f"""
                SELECT total_usage, total_charge, valley_usage, flat_usage, peak_usage, tip_usage
                FROM {table_name}
                WHERE user_id = ? AND {period_key} = ?
                """,
                (self.user_id, str(period_value).strip()),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return {
                "total_usage": self._safe_float(row[0], default=None),
                "total_charge": self._safe_float(row[1], default=None),
                "valley_usage": self._safe_float(row[2], default=0.0),
                "flat_usage": self._safe_float(row[3], default=0.0),
                "peak_usage": self._safe_float(row[4], default=0.0),
                "tip_usage": self._safe_float(row[5], default=0.0),
            }
        finally:
            cursor.close()

    def sync_yearly_from_monthly(self, year: str) -> bool:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return False

        cursor = self.connect.cursor()
        try:
            cursor.execute(
                f"""
                SELECT
                    COALESCE(SUM(total_usage), 0),
                    COALESCE(SUM(total_charge), 0),
                    COALESCE(SUM(valley_usage), 0),
                    COALESCE(SUM(flat_usage), 0),
                    COALESCE(SUM(peak_usage), 0),
                    COALESCE(SUM(tip_usage), 0)
                FROM {self.MONTHLY_TABLE}
                WHERE user_id = ? AND substr(month, 1, 4) = ?
                """,
                (self.user_id, str(year).strip()),
            )
            monthly_sum = cursor.fetchone()
            if monthly_sum is None:
                return False

            return self.insert_yearly_data(
                {
                    "year": year,
                    "total_usage": self._safe_float(monthly_sum[0], default=0.0),
                    "total_charge": self._safe_float(monthly_sum[1], default=0.0),
                    "valley_usage": self._safe_float(monthly_sum[2], default=0.0),
                    "flat_usage": self._safe_float(monthly_sum[3], default=0.0),
                    "peak_usage": self._safe_float(monthly_sum[4], default=0.0),
                    "tip_usage": self._safe_float(monthly_sum[5], default=0.0),
                }
            )
        finally:
            cursor.close()

    def sync_monthly_from_daily(self, month: str) -> bool:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return False

        cursor = self.connect.cursor()
        try:
            cursor.execute(
                f"""
                SELECT
                    COALESCE(SUM(total_usage), 0),
                    COALESCE(SUM(total_charge), 0),
                    COALESCE(SUM(valley_usage), 0),
                    COALESCE(SUM(flat_usage), 0),
                    COALESCE(SUM(peak_usage), 0),
                    COALESCE(SUM(tip_usage), 0),
                    COUNT(*)
                FROM {self.DAILY_TABLE}
                WHERE user_id = ? AND substr(date, 1, 7) = ?
                """,
                (self.user_id, str(month).strip()),
            )
            daily_sum = cursor.fetchone()
            if daily_sum is None or daily_sum[6] == 0:
                return False

            return self.insert_monthly_data(
                {
                    "month": month,
                    "total_usage": self._safe_float(daily_sum[0], default=0.0),
                    "total_charge": self._safe_float(daily_sum[1], default=0.0),
                    "valley_usage": self._safe_float(daily_sum[2], default=0.0),
                    "flat_usage": self._safe_float(daily_sum[3], default=0.0),
                    "peak_usage": self._safe_float(daily_sum[4], default=0.0),
                    "tip_usage": self._safe_float(daily_sum[5], default=0.0),
                }
            )
        finally:
            cursor.close()

    def _upsert_period_data(self, table_name: str, period_key: str, data: dict) -> bool:
        if self.connect is None or self.user_id is None:
            logging.error("Database connection is not established.")
            return False

        try:
            period_value = str(data[period_key]).strip()
            total_usage = float(data["total_usage"])
            total_charge = self._safe_float(data.get("total_charge"), default=None)
            valley_usage = self._safe_float(data.get("valley_usage"), default=0.0)
            flat_usage = self._safe_float(data.get("flat_usage"), default=0.0)
            peak_usage = self._safe_float(data.get("peak_usage"), default=0.0)
            tip_usage = self._safe_float(data.get("tip_usage"), default=0.0)
            self.connect.execute(
                f"""
                INSERT INTO {table_name} (
                    user_id, {period_key}, total_usage, total_charge,
                    valley_usage, flat_usage, peak_usage, tip_usage
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, {period_key}) DO UPDATE SET
                    total_usage = excluded.total_usage,
                    total_charge = COALESCE(excluded.total_charge, {table_name}.total_charge),
                    valley_usage = COALESCE(excluded.valley_usage, {table_name}.valley_usage),
                    flat_usage = COALESCE(excluded.flat_usage, {table_name}.flat_usage),
                    peak_usage = COALESCE(excluded.peak_usage, {table_name}.peak_usage),
                    tip_usage = COALESCE(excluded.tip_usage, {table_name}.tip_usage),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    self.user_id,
                    period_value,
                    total_usage,
                    total_charge,
                    valley_usage,
                    flat_usage,
                    peak_usage,
                    tip_usage,
                ),
            )
            self.connect.commit()
            return True
        except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            logging.error("Failed to insert %s data: %s", table_name, exc)
            return False

    def _migrate_legacy_tables(self, user_id: str) -> None:
        assert self.connect is not None
        legacy_daily = f"daily{user_id}"
        legacy_data = f"data{user_id}"
        if not self._table_exists(legacy_daily) and not self._table_exists(legacy_data):
            return

        logging.info("Migrating legacy tables for user %s", user_id)
        legacy_metrics: dict[str, str] = {}

        if self._table_exists(legacy_daily):
            cursor = self.connect.cursor()
            try:
                cursor.execute(f"SELECT date, usage FROM {legacy_daily}")
                for date, usage in cursor.fetchall():
                    self.insert_daily_data(
                        {
                            "date": date,
                            "total_usage": usage,
                        }
                    )
            finally:
                cursor.close()

        if self._table_exists(legacy_data):
            cursor = self.connect.cursor()
            try:
                cursor.execute(f"SELECT name, value FROM {legacy_data}")
                legacy_metrics = {name: value for name, value in cursor.fetchall()}
            finally:
                cursor.close()

        self._migrate_legacy_monthly(legacy_metrics)
        self._migrate_legacy_daily_breakdown(legacy_metrics)
        self._migrate_legacy_yearly(legacy_metrics)

    def _migrate_legacy_monthly(self, metrics: dict[str, str]) -> None:
        grouped: dict[str, dict[str, Optional[float]]] = {}
        for name, value in metrics.items():
            match = LEGACY_MONTH_PATTERN.match(name)
            if not match:
                continue
            month = match.group("start")[:7]
            field = match.group("field")
            grouped.setdefault(
                month,
                {
                    "total_usage": 0.0,
                    "total_charge": None,
                    "valley_usage": 0.0,
                    "flat_usage": 0.0,
                    "peak_usage": 0.0,
                    "tip_usage": 0.0,
                },
            )
            grouped[month][f"total_{field}"] = self._safe_float(value, default=None)

        for month, payload in grouped.items():
            if payload["total_usage"] is None:
                continue
            self.insert_monthly_data({"month": month, **payload})

    def _migrate_legacy_daily_breakdown(self, metrics: dict[str, str]) -> None:
        daily_date = metrics.get("daily_date")
        daily_usage = self._safe_float(metrics.get("daily_usage"), default=None)
        if daily_date is None or daily_usage is None:
            return
        self.insert_daily_data(
            {
                "date": daily_date.strip(),
                "total_usage": daily_usage,
                "total_charge": None,
                "valley_usage": self._safe_float(metrics.get("daily_valley_usage"), default=0.0),
                "flat_usage": self._safe_float(metrics.get("daily_flat_usage"), default=0.0),
                "peak_usage": self._safe_float(metrics.get("daily_peak_usage"), default=0.0),
                "tip_usage": self._safe_float(metrics.get("daily_tip_usage"), default=0.0),
            }
        )

    def _migrate_legacy_yearly(self, metrics: dict[str, str]) -> None:
        yearly_usage = self._safe_float(metrics.get("yearly_usage"), default=None)
        yearly_charge = self._safe_float(metrics.get("yearly_charge"), default=None)
        if yearly_usage is None:
            return

        year = self._detect_year(metrics)
        self.insert_yearly_data(
            {
                "year": year,
                "total_usage": yearly_usage,
                "total_charge": yearly_charge,
                "valley_usage": 0.0,
                "flat_usage": 0.0,
                "peak_usage": 0.0,
                "tip_usage": 0.0,
            }
        )

    def _detect_year(self, metrics: dict[str, str]) -> str:
        daily_date = metrics.get("daily_date")
        if daily_date:
            return daily_date.strip()[:4]
        for key in metrics:
            match = LEGACY_MONTH_PATTERN.match(key)
            if match:
                return match.group("start")[:4]
        return str(datetime.now().year)

    def _table_exists(self, table_name: str) -> bool:
        assert self.connect is not None
        cursor = self.connect.cursor()
        try:
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (table_name,),
            )
            return cursor.fetchone() is not None
        finally:
            cursor.close()

    def _safe_float(self, value: Any, default: Optional[float] = 0.0) -> Optional[float]:
        if value is None:
            return default
        text = str(value).strip()
        if not text:
            return default
        try:
            return float(text)
        except (TypeError, ValueError):
            logging.debug("Failed to parse float value: %s", value)
            return default

    def close_connect(self) -> None:
        if self.connect is not None:
            self.connect.close()
            self.connect = None
            self.user_id = None
            logging.info("SQLite database connection closed.")
