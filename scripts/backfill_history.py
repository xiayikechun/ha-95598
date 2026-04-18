import logging
import os
import sys
from pathlib import Path

from data_fetcher import DataFetcher
from error_watcher import ErrorWatcher


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"


def logger_init(level: str):
    logger = logging.getLogger()
    logger.setLevel(level)
    logging.getLogger("urllib3").setLevel(logging.CRITICAL)
    fmt = logging.Formatter("%(asctime)s  [%(levelname)s] ---- %(message)s", "%Y-%m-%d %H:%M:%S")
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(fmt)
    logger.handlers.clear()
    logger.addHandler(handler)


def main():
    if 'PYTHON_IN_DOCKER' not in os.environ:
        import dotenv
        dotenv.load_dotenv(verbose=True)

    phone_number = os.getenv("PHONE_NUMBER")
    password = os.getenv("PASSWORD")
    log_level = os.getenv("LOG_LEVEL", "INFO")
    start_year = os.getenv("BACKFILL_START_YEAR")
    end_year = os.getenv("BACKFILL_END_YEAR")

    logger_init(log_level)
    ErrorWatcher.init(root_dir=str(DATA_DIR), screenshot_dir=str(DATA_DIR / "pages"))

    if not phone_number or not password:
        raise RuntimeError("PHONE_NUMBER and PASSWORD must be configured for history backfill.")

    fetcher = DataFetcher(phone_number, password)
    fetcher.backfill_history(start_year=start_year, end_year=end_year)


if __name__ == "__main__":
    main()
