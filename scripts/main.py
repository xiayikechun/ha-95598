import logging
import logging.config
import os
import sys
import time
import schedule
import random
from pathlib import Path
from error_watcher import ErrorWatcher
from sensor_updator import SensorUpdator
from datetime import datetime,timedelta
from const import *
from data_fetcher import DataFetcher
from tou_price import TimeOfUsePriceResolver


ROOT_DIR = Path(__file__).resolve().parent.parent
LOCAL_DATA_DIR = ROOT_DIR / "data"

def main():
    global RETRY_TIMES_LIMIT
    if 'PYTHON_IN_DOCKER' not in os.environ:
        # 读取 .env 文件
        import dotenv
        dotenv.load_dotenv(verbose=True)

    try:
        PHONE_NUMBER = os.getenv("PHONE_NUMBER")
        logging.info(f"read env PHONE_NUMBER : {PHONE_NUMBER}")
        PASSWORD = os.getenv("PASSWORD")
        HASS_URL = os.getenv("HASS_URL")
        JOB_START_TIME = os.getenv("JOB_START_TIME","07:00" )
        JOB_TIMES = int(os.getenv("JOB_TIMES",2 ))
        LOG_LEVEL = os.getenv("LOG_LEVEL","INFO")
        VERSION = os.getenv("VERSION")
        RETRY_TIMES_LIMIT = int(os.getenv("RETRY_TIMES_LIMIT", 5))

        logger_init(LOG_LEVEL)
        if 'PYTHON_IN_DOCKER' in os.environ:
            logging.info("The current run uses the Docker environment.")
        else:
            logging.info("The current run uses the local environment.")
    except Exception as e:
        logging.error(f"Failing to read the .env file, the program will exit with an error message: {e}.")
        sys.exit()

    logging.info(f"The current repository version is {VERSION}, and the repository address is https://github.com/ARC-MX/sgcc_electricity_new.git")
    current_datetime = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logging.info(f"The current date is {current_datetime}.")
    logging.info("TOU price config path: %s", TimeOfUsePriceResolver().config_path)

    error_root = str(LOCAL_DATA_DIR)
    screenshot_dir = str(LOCAL_DATA_DIR / 'pages')
    logging.info(f"start init ErrorWatcher")
    ErrorWatcher.init(root_dir=error_root, screenshot_dir=screenshot_dir)
    logging.info(f'ErrorWatcher init done!')
    fetcher = DataFetcher(PHONE_NUMBER, PASSWORD)
    updator = SensorUpdator()

    # 基础时间
    base_time = datetime.strptime(JOB_START_TIME, "%H:%M")

    # 每天执行 JOB_TIMES 次
    for i in range(JOB_TIMES):
        # 生成随机延迟时间（-10分钟到+10分钟）
        random_delay_minutes = random.randint(-10, 10)
        final_time = base_time + timedelta(hours=(24 / JOB_TIMES) * i) + timedelta(minutes=random_delay_minutes)
        run_time_str = final_time.strftime("%H:%M")
        logging.info(f"Scheduled job will run at {run_time_str} every day")
        schedule.every().day.at(run_time_str).do(run_task, fetcher)

    # 每5分钟重发一次数据，防止HA重启后数据丢失
    schedule.every(5).minutes.do(updator.republish)

    # 启动时先尝试从缓存恢复
    # 只有“今天的缓存完整”时才跳过启动抓取；如果缓存只是部分完成，则恢复后继续补抓。
    republished = updator.republish()
    if republished and updator.should_skip_startup_fetch():
        logging.info("Data restored from complete cache, skipping startup fetch to protect account.")
    else:
        logging.info("Cache is missing, stale, or incomplete. Fetching data from State Grid...")
        run_task(fetcher)

    while True:
        schedule.run_pending()
        time.sleep(1)


def run_task(data_fetcher: DataFetcher):
    for retry_times in range(1, RETRY_TIMES_LIMIT + 1):
        try:
            data_fetcher.fetch()
            return
        except Exception as e:
            logging.error(f"state-refresh task failed, reason is [{e}], {RETRY_TIMES_LIMIT - retry_times} retry times left.")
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
