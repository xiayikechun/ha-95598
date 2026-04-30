import logging
import os
import sys
import time
import random
from datetime import datetime, timedelta
from pathlib import Path

import schedule

from data_fetcher import DataFetcher
from error_watcher import ErrorWatcher
from sensor_updator import SensorUpdator
from tou_price import TimeOfUsePriceResolver


LOCAL_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

def main():
    if "PYTHON_IN_DOCKER" not in os.environ:
        import dotenv
        dotenv.load_dotenv(verbose=True)

    try:
        phone_number = os.getenv("PHONE_NUMBER")
        password = os.getenv("PASSWORD")
        job_start_time = os.getenv("JOB_START_TIME", "07:00")
        job_times = int(os.getenv("JOB_TIMES", 2))
        log_level = os.getenv("LOG_LEVEL", "INFO")
        version = os.getenv("VERSION")
        retry_times_limit = int(os.getenv("RETRY_TIMES_LIMIT", 5))

        logger_init(log_level)
        if "PYTHON_IN_DOCKER" in os.environ:
            logging.info("The current run uses the Docker environment.")
        else:
            logging.info("The current run uses the local environment.")
    except Exception as exc:
        logging.error("Failed to read runtime configuration: %s", exc)
        sys.exit()

    logging.info(
        "The current repository version is %s, and the repository address is https://github.com/ARC-MX/sgcc_electricity_new.git",
        version,
    )
    current_datetime = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logging.info("The current date is %s.", current_datetime)
    logging.info("TOU price config path: %s", TimeOfUsePriceResolver().config_path)

    error_root = str(LOCAL_DATA_DIR)
    screenshot_dir = str(LOCAL_DATA_DIR / "pages")
    logging.info("Start init ErrorWatcher")
    ErrorWatcher.init(root_dir=error_root, screenshot_dir=screenshot_dir)
    logging.info("ErrorWatcher init done")
    updator = SensorUpdator()
    fetcher = DataFetcher(phone_number, password, updator=updator)

    base_time = datetime.strptime(job_start_time, "%H:%M")

    for i in range(job_times):
        random_delay_minutes = random.randint(-10, 10)
        final_time = base_time + timedelta(hours=(24 / job_times) * i) + timedelta(minutes=random_delay_minutes)
        run_time_str = final_time.strftime("%H:%M")
        logging.info("Scheduled job will run at %s every day", run_time_str)
        schedule.every().day.at(run_time_str).do(run_task, fetcher, retry_times_limit)

    schedule.every(5).minutes.do(updator.republish)

    republished = updator.republish()
    if republished and updator.should_skip_startup_fetch():
        logging.info("Data restored from complete cache, skipping startup fetch to protect account.")
    else:
        logging.info("Cache is missing, stale, or incomplete. Fetching data from State Grid...")
        run_task(fetcher, retry_times_limit)

    while True:
        schedule.run_pending()
        time.sleep(1)


def run_task(data_fetcher: DataFetcher, retry_times_limit: int):
    for retry_times in range(1, retry_times_limit + 1):
        try:
            data_fetcher.fetch()
            return
        except Exception as exc:
            logging.error(
                "state-refresh task failed, reason is [%s], %s retry times left.",
                exc,
                retry_times_limit - retry_times,
            )
            continue

def logger_init(level: str):
    logger = logging.getLogger()
    logger.setLevel(level)
    logger.handlers.clear()
    logging.getLogger("urllib3").setLevel(logging.CRITICAL)
    format = logging.Formatter("%(asctime)s  [%(levelname)s] ---- %(message)s", "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(stream=sys.stdout)
    sh.setFormatter(format)
    logger.addHandler(sh)


if __name__ == "__main__":
    main()
