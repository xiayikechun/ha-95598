import os
import sqlite3

from db import SqliteDB


def test_sqlite_three_table_schema(tmp_path) -> None:
    db_path = tmp_path / "test_homeassistant.db"
    os.environ["DB_NAME"] = str(db_path)
    db = SqliteDB()

    try:
        assert db.connect_user_db("test_user") is True
        assert db.insert_daily_data(
            {
                "date": "2026-04-15",
                "total_usage": 5.26,
                "total_charge": None,
                "valley_usage": 1.0,
                "flat_usage": 2.0,
                "peak_usage": 2.26,
                "tip_usage": 0.0,
            }
        ) is True
        assert db.insert_monthly_data(
            {
                "month": "2026-04",
                "total_usage": 146,
                "total_charge": 64.17,
                "valley_usage": 0,
                "flat_usage": 0,
                "peak_usage": 0,
                "tip_usage": 0,
            }
        ) is True
        assert db.insert_yearly_data(
            {
                "year": "2026",
                "total_usage": 495,
                "total_charge": 228.91,
                "valley_usage": 0,
                "flat_usage": 0,
                "peak_usage": 0,
                "tip_usage": 0,
            }
        ) is True
        db.close_connect()

        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("SELECT user_id, date, total_usage FROM daily_usage")
        assert cur.fetchone() == ("test_user", "2026-04-15", 5.26)

        cur.execute("SELECT user_id, month, total_usage, total_charge FROM monthly_usage")
        assert cur.fetchone() == ("test_user", "2026-04", 146.0, 64.17)

        cur.execute("SELECT user_id, year, total_usage, total_charge FROM yearly_usage")
        assert cur.fetchone() == ("test_user", "2026", 495.0, 228.91)
        conn.close()
    finally:
        os.environ.pop("DB_NAME", None)


def test_sqlite_migrates_legacy_tables(tmp_path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("CREATE TABLE dailytest_user (date DATE PRIMARY KEY NOT NULL, usage REAL NOT NULL)")
    cur.execute("CREATE TABLE datatest_user (name TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)")
    cur.execute("INSERT INTO dailytest_user VALUES ('2026-04-15', 5.26)")
    cur.execute("INSERT INTO datatest_user VALUES ('daily_date', '2026-04-15')")
    cur.execute("INSERT INTO datatest_user VALUES ('daily_usage', '5.26')")
    cur.execute("INSERT INTO datatest_user VALUES ('yearly_usage', '495')")
    cur.execute("INSERT INTO datatest_user VALUES ('yearly_charge', '228.91')")
    cur.execute("INSERT INTO datatest_user VALUES ('2026-03-01 00:00:00-2026-03-31 00:00:00usage', '146')")
    cur.execute("INSERT INTO datatest_user VALUES ('2026-03-01 00:00:00-2026-03-31 00:00:00charge', '64.17')")
    conn.commit()
    conn.close()

    os.environ["DB_NAME"] = str(db_path)
    db = SqliteDB()
    try:
        assert db.connect_user_db("test_user") is True
        db.close_connect()

        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("SELECT user_id, date, total_usage FROM daily_usage WHERE user_id = ?", ("test_user",))
        assert cur.fetchone() == ("test_user", "2026-04-15", 5.26)

        cur.execute("SELECT user_id, month, total_usage, total_charge FROM monthly_usage WHERE user_id = ?", ("test_user",))
        assert cur.fetchone() == ("test_user", "2026-03", 146.0, 64.17)

        cur.execute("SELECT user_id, year, total_usage, total_charge FROM yearly_usage WHERE user_id = ?", ("test_user",))
        assert cur.fetchone() == ("test_user", "2026", 495.0, 228.91)
        conn.close()
    finally:
        os.environ.pop("DB_NAME", None)


def test_sync_yearly_from_monthly_aggregates_tou(tmp_path) -> None:
    db_path = tmp_path / "aggregate.db"
    os.environ["DB_NAME"] = str(db_path)
    db = SqliteDB()
    try:
        assert db.connect_user_db("test_user") is True
        assert db.insert_monthly_data(
            {
                "month": "2026-02",
                "total_usage": 100,
                "total_charge": 43.63,
                "valley_usage": 32,
                "flat_usage": 33,
                "peak_usage": 35,
                "tip_usage": 0,
            }
        )
        assert db.insert_monthly_data(
            {
                "month": "2026-03",
                "total_usage": 146,
                "total_charge": 64.17,
                "valley_usage": 45,
                "flat_usage": 47,
                "peak_usage": 54,
                "tip_usage": 0,
            }
        )
        assert db.sync_yearly_from_monthly("2026") is True
        db.close_connect()

        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute(
            "SELECT user_id, year, total_usage, total_charge, valley_usage, flat_usage, peak_usage, tip_usage FROM yearly_usage WHERE user_id = ?",
            ("test_user",),
        )
        row = cur.fetchone()
        assert row[0] == "test_user"
        assert row[1] == "2026"
        assert row[2] == 246.0
        assert round(row[3], 2) == 107.8
        assert row[4:] == (77.0, 80.0, 89.0, 0.0)
        conn.close()
    finally:
        os.environ.pop("DB_NAME", None)
