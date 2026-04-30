import logging
import os
import re
import time
import json

import random
import base64
from datetime import datetime
from datetime import timedelta
from selenium import webdriver
from selenium.webdriver import ActionChains
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.wait import WebDriverWait
from sensor_updater import SensorUpdater
from error_watcher import ErrorWatcher
from typing import Optional
from page_tracer import PageTracer
from session_manager import SessionManager
from tencent_captcha import TencentCaptchaHandler
from captcha_solver import SliderImageSolver

from const import BALANCE_URL, ELECTRIC_BILL_SUMMARY_URL, ELECTRIC_USAGE_URL, HOME_URL, LOGIN_URL

import numpy as np
from io import BytesIO
from pathlib import Path
from PIL import Image
from onnx import ONNX
from tou_price import TimeOfUsePriceResolver


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

class DataFetcher:

    def __init__(self, username: str, password: str, updater=None):
        if 'PYTHON_IN_DOCKER' not in os.environ:
            import dotenv
            dotenv.load_dotenv(verbose=True)
        self._username = username
        self._password = password
        self.updater = updater
        self.onnx = ONNX("./captcha.onnx")

        self.DRIVER_IMPLICITY_WAIT_TIME = int(os.getenv("DRIVER_IMPLICITY_WAIT_TIME", 60))
        self.RETRY_TIMES_LIMIT = int(os.getenv("RETRY_TIMES_LIMIT", 5))
        self.RETRY_WAIT_TIME_OFFSET_UNIT = int(os.getenv("RETRY_WAIT_TIME_OFFSET_UNIT", 5))
        self.IGNORE_USER_ID = os.getenv("IGNORE_USER_ID", "xxxxx,xxxxx").split(",")
        self.QR_CODE_LOGIN_WAIT_COUNT = int(os.getenv("QR_CODE_LOGIN_WAIT_COUNT", 7))
        self.QR_CODE_LOGIN_WAIT_TIME_INTERVAL_UNIT = int(os.getenv("QR_CODE_LOGIN_WAIT_TIME_INTERVAL_UNIT", 10))
        self.tou_price_resolver = TimeOfUsePriceResolver()
        self.page_tracer = PageTracer(DATA_DIR / "pages")
        self.session_manager = SessionManager(
            session_file=DATA_DIR / "sgcc_session.json",
            can_use_session=self._can_use_session,
            log_page_state=self._log_page_state,
            step_sleep=self._step_sleep,
        )
        self.tencent_captcha = TencentCaptchaHandler(
            trace_dir=self._trace_dir,
            log_page_state=self._log_page_state,
            step_sleep=self._step_sleep,
            confirm_login_success=self._confirm_login_success,
        )
        self.slider_solver = SliderImageSolver(self.onnx)
        self._init_db()

    def _init_db(self):
        self.db_type = os.getenv("DB_TYPE", "None").lower()
        if self.db_type == 'sqlite':
            from db import SqliteDB
            self.db = SqliteDB()
            logging.info("Using SQLite database to store data.")
        else:
            self.db = None
            if self.db_type not in ('none', ''):
                logging.warning("Unsupported DB_TYPE=%s, database storage disabled.", self.db_type)
            logging.info("No database will be used to store data.")

    def _trace_dir(self) -> Path:
        return self.page_tracer.ensure_trace_dir()

    def _resolve_trace_label(self, label: Optional[str] = None) -> str:
        return self.page_tracer.resolve_label(label, caller_depth=3)

    def _log_page_state(self, driver, label: Optional[str] = None) -> None:
        self.page_tracer.log_page_state(driver, label)

    def _clear_persisted_session(self) -> None:
        self.session_manager.clear()

    def _save_session(self, driver) -> None:
        self.session_manager.save(driver)

    def _can_use_session(self, driver) -> bool:
        return SessionManager.is_session_usable(driver)

    def _restore_session(self, driver) -> bool:
        return self.session_manager.restore(driver)

    def _progress_date(self) -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def _is_progress_current(self, progress: dict) -> bool:
        return (progress or {}).get("fetch_date") == self._progress_date()

    def _has_completed_stage(self, progress: dict, stage: str) -> bool:
        stage_order = {
            "none": 0,
            "balance": 1,
            "yearly": 2,
            "monthly": 3,
            "daily": 4,
            "tou": 5,
            "persist": 6,
            "billing": 7,
            "complete": 8,
        }
        current_stage = (progress or {}).get("stage", "none")
        return stage_order.get(current_stage, 0) >= stage_order.get(stage, 0)

    def _step_sleep(self, driver, label: Optional[str] = None, multiplier: int = 1) -> None:
        step_label = self._resolve_trace_label(label)
        seconds = self.RETRY_WAIT_TIME_OFFSET_UNIT * multiplier
        logging.info("Sleep %ss for step [%s]", seconds, step_label)
        time.sleep(seconds)

    def _click_button(self, driver, button_search_type, button_search_key):
        """Click an element only after it becomes clickable."""
        self._log_page_state(driver, f"before_click_{button_search_key}")
        click_element = driver.find_element(button_search_type, button_search_key)
        WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.element_to_be_clickable(click_element))
        driver.execute_script("arguments[0].click();", click_element)

    def _sliding_track(self, driver, distance, slider_selector=".tencent-captcha-dy__slider-block"):
        """Human-like sliding: accelerate → cruise → decelerate → micro-rebound."""
        slider = driver.find_element(By.CSS_SELECTOR, slider_selector)
        ActionChains(driver).click_and_hold(slider).perform()

        moved = 0
        accel_end = distance * 0.4
        cruise_end = distance * 0.8

        while moved < distance:
            remaining = distance - moved
            if moved < accel_end:
                step = random.randint(8, 16)
                delay = random.uniform(0.005, 0.02)
            elif moved < cruise_end:
                step = random.randint(4, 10)
                delay = random.uniform(0.01, 0.03)
            else:
                step = random.randint(1, 4)
                delay = random.uniform(0.02, 0.06)

            step = min(step, remaining)
            y_jitter = random.uniform(-1, 1)
            ActionChains(driver).move_by_offset(xoffset=step, yoffset=y_jitter).perform()
            moved += step
            time.sleep(delay)

        # micro-rebound before releasing
        rebound = random.randint(1, 3)
        ActionChains(driver).move_by_offset(xoffset=-rebound, yoffset=0).perform()
        time.sleep(random.uniform(0.05, 0.15))
        ActionChains(driver).release().perform()

    @staticmethod
    def _get_tencent_network_status(driver) -> str:
        try:
            return (
                driver.execute_script(
                    """
                    const el = document.querySelector('.tencent-captcha-dy__network-status-text');
                    return el ? (el.innerText || el.textContent || '').trim() : '';
                    """
                )
                or ""
            )
        except Exception:
            return ""

    def _refresh_tencent_captcha(self, driver, reason: str) -> bool:
        try:
            refresh = WebDriverWait(driver, 3).until(
                lambda d: d.execute_script(
                    """
                    return Array.from(document.querySelectorAll('.tencent-captcha-dy__footer-icon--refresh'))
                      .find((el) => {
                        const rect = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
                      }) || null;
                    """
                )
            )
            driver.execute_script("arguments[0].click();", refresh)
            logging.info("Refreshed Tencent captcha because %s.", reason)
            self._step_sleep(driver, f"after_refresh_tencent_captcha_{reason}")
            return True
        except Exception as exc:
            logging.warning("Failed to refresh Tencent captcha when %s: %s", reason, exc)
            return False

    def _get_slide_verify_canvas_payload(self, driver):
        """Return the Tencent slide captcha background image and width when available."""
        selectors = [
            ".tencent-captcha-dy__verify-bg-img",
            ".tencent-captcha-dy__verify-bg",
            ".tencent-captcha-dy__image-area",
            ".tencent-captcha-dy__body-wrap",
            ".tencent-captcha-dy__verify-bg img",
            ".tencent-captcha-dy__verify-bg canvas",
        ]
        try:
            WebDriverWait(driver, min(self.DRIVER_IMPLICITY_WAIT_TIME, 8)).until(
                lambda d: d.current_url != LOGIN_URL
                or self.tencent_captcha.has_captcha(d)
            )
        except Exception:
            pass
        widget = self.tencent_captcha._get_visible_widget(driver)
        if widget is None:
            logging.info("Tencent slide payload capture skipped because no visible captcha widget was found.")
            return None, None
        for selector in selectors:
            try:
                element = self.tencent_captcha.get_visible_descendant(
                    driver,
                    [selector],
                    min_width=60,
                    min_height=40,
                )
                if not element:
                    logging.info("Tencent slide selector %s not found in visible widget.", selector)
                    continue
                displayed = element.is_displayed()
                rect = element.rect or {}
                width = rect.get("width") or 0
                height = rect.get("height") or 0
                logging.info(
                    "Tencent slide selector %s found in visible widget: displayed=%s rect=%s",
                    selector,
                    displayed,
                    rect,
                )
                if not displayed or width < 40 or height < 40:
                    logging.info(
                        "Tencent slide selector %s skipped because visible size is invalid: width=%s height=%s",
                        selector,
                        width,
                        height,
                    )
                    continue
                image = self.tencent_captcha.capture_element_image(driver, element)
                if not image or len(image) < 256:
                    logging.info(
                        "Tencent slide selector %s skipped because image bytes are too small: %s",
                        selector,
                        0 if not image else len(image),
                    )
                    continue
                logging.info(
                    "Tencent slide selector %s captured successfully: width=%s bytes=%s",
                    selector,
                    width,
                    len(image),
                )
                return image, width
            except Exception as exc:
                logging.info("Tencent slide selector %s capture failed: %s", selector, exc)
                continue
        return None, None

    def _solve_slide_captcha(self, driver, retry_times: int, slider_selector: str) -> bool:
        if self._confirm_login_success(driver):
            return True

        try:
            # 先确保滑块可见，再抓背景图进行距离识别
            driver.find_element(By.CSS_SELECTOR, slider_selector)
            network_status = self._get_tencent_network_status(driver)
            if "RK001" in network_status or "超时" in network_status:
                self._refresh_tencent_captcha(driver, "rk001")
            im_info, canvas_width = self._get_slide_verify_canvas_payload(driver)
        except Exception as exc:
            if self._confirm_login_success(driver):
                return True
            logging.warning("Unexpected error while preparing Tencent slide CAPTCHA [%s]: %s", slider_selector, exc)
            return False

        if self._confirm_login_success(driver):
            return True
        if not im_info or not canvas_width:
            self._refresh_tencent_captcha(driver, "missing_image")
            logging.warning("Tencent slide CAPTCHA image is not available after login submit.")
            return False

        background_image = Image.open(BytesIO(im_info)).convert("RGB")
        logging.info("Get Tencent slide captcha image successfully.\r")
        result = self.slider_solver.solve_distance(background_image, canvas_width)
        logging.info(
            "Tencent CAPTCHA distance=%s, img_distance=%.3f, canvas_width=%s, scale=%.3f, sliding_scale=%.3f, scaled=%s\r",
            result["distance"],
            result["img_distance"],
            canvas_width,
            result["scale"],
            result["sliding_scale"],
            result["scaled_distance"],
        )

        self._sliding_track(driver, result["scaled_distance"], slider_selector=slider_selector)
        self._step_sleep(driver, f"after_sliding_captcha_attempt_{retry_times}")

        if self._confirm_login_success(driver):
            return True

        if driver.current_url == LOGIN_URL:
            try:
                error = self._get_error_message(driver, "//div[@class='errmsg-tip']//span")
                network_status = self._get_tencent_network_status(driver)
                if "RK001" in network_status or "超时" in network_status:
                    logging.info("Tencent slide CAPTCHA is in network error state [%s].", network_status)
                    self._refresh_tencent_captcha(driver, "post_slide_rk001")
                    return False
                if error:
                    logging.info("Tencent slide CAPTCHA recognition failed [%s] and reloaded.\r", error)
                else:
                    logging.info("Tencent slide CAPTCHA recognition failed and reloaded.\r")

                self._click_button(driver, By.CSS_SELECTOR, "button.el-button.el-button--primary")
                self._step_sleep(driver, f"after_reload_login_attempt_{retry_times}")
            except Exception:
                logging.debug(
                    "Tencent slide login failed, maybe caused by invalid captcha, %s retry times left.",
                    self.RETRY_TIMES_LIMIT - retry_times,
                )
            return False

        return True

    def _confirm_login_success(self, driver) -> bool:
        """Verify whether the browser has left the login page with a usable authenticated session."""
        try:
            current_url = driver.current_url or ""
            if current_url.startswith(LOGIN_URL):
                return False
            if self._can_use_session(driver):
                return True

            driver.get(BALANCE_URL)
            WebDriverWait(driver, min(self.DRIVER_IMPLICITY_WAIT_TIME, 10)).until(
                lambda d: not (d.current_url or "").startswith(LOGIN_URL)
            )
            return self._can_use_session(driver)
        except Exception as exc:
            logging.debug("Failed to confirm login success after redirect: %s", exc)
            return False

    def _wait_for_post_password_login_state(self, driver, timeout: int = 12) -> str:
        try:
            WebDriverWait(driver, timeout).until(
                lambda d: self._confirm_login_success(d)
                or self.tencent_captcha.has_captcha(d)
                or bool(self._get_error_message(d, "//div[@class='errmsg-tip']//span"))
            )
        except Exception:
            pass

        if self._confirm_login_success(driver):
            return "success"
        if self.tencent_captcha.has_captcha(driver):
            return "captcha"
        if self._get_error_message(driver, "//div[@class='errmsg-tip']//span"):
            return "error"
        return "unknown"

    def _get_webdriver(self):
        browser_window_size = os.getenv("BROWSER_WINDOW_SIZE", "1158,848")
        browser_language = os.getenv("BROWSER_LANGUAGE", "zh-HK,zh,en-US,en,zh-CN")
        browser_ua = os.getenv(
            "BROWSER_USER_AGENT",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
        )
        browser_device_scale_factor = float(os.getenv("BROWSER_DEVICE_SCALE_FACTOR", "2"))
        browser_language_primary = browser_language.split(",")[0]
        chrome_options = webdriver.ChromeOptions()
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--start-maximized")
        chrome_options.add_argument(f"--window-size={browser_window_size}")
        chrome_options.add_argument(f"--lang={browser_language_primary}")
        chrome_options.add_argument("--disable-features=Translate")
        chrome_options.add_argument(f"--force-device-scale-factor={browser_device_scale_factor}")
        chrome_options.add_argument("--high-dpi-support=1")
        chrome_options.add_argument("--password-store=basic")
        chrome_options.add_argument("--use-mock-keychain")

        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
        chrome_options.add_experimental_option("useAutomationExtension", False)
        chrome_options.add_argument(f"user-agent={browser_ua}")
        chrome_options.add_experimental_option(
            "prefs",
            {
                "intl.accept_languages": browser_language,
                "credentials_enable_service": False,
                "profile.password_manager_enabled": False,
            },
        )
        chrome_options.set_capability("goog:loggingPrefs", {"performance": "ALL", "browser": "ALL"})

        if "PYTHON_IN_DOCKER" in os.environ:
            chrome_options.binary_location = "/usr/bin/chromium"
            service = ChromeService(executable_path="/usr/bin/chromedriver")
        else:
            service = ChromeService()

        driver = webdriver.Chrome(
            options=chrome_options,
            service=service,
        )
        driver.implicitly_wait(self.DRIVER_IMPLICITY_WAIT_TIME)
        return driver

    @ErrorWatcher.watch
    def _login(self, driver, phone_code = False):
        try:
            driver.get(LOGIN_URL)
            self._log_page_state(driver, "after_open_login_url")
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME * 3).until(EC.visibility_of_element_located((By.CLASS_NAME, "user")))
        except:
            logging.debug(f"Login failed, open URL: {LOGIN_URL} failed.")
        logging.info(f"Open LOGIN_URL:{LOGIN_URL}.\r")
        self._step_sleep(driver, "login_page_load")
        # swtich to username-password login page
        # 临时关闭隐式等待，避免与 WebDriverWait 叠加导致超时
        driver.implicitly_wait(0)
        try:
            WebDriverWait(driver, 10).until(
                EC.invisibility_of_element_located((By.CLASS_NAME, 'el-loading-mask')))
        finally:
            driver.implicitly_wait(self.DRIVER_IMPLICITY_WAIT_TIME)  # 恢复隐式等待

        element = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            EC.presence_of_element_located((By.CLASS_NAME, 'user')))
        driver.execute_script("arguments[0].click();", element)
        logging.info("find_element 'user'.\r")
        self._click_button(driver, By.XPATH, '//*[@id="login_box"]/div[1]/div[1]/div[2]/span')
        self._step_sleep(driver, "after_switch_to_password_tab")
        # click agree button
        self._click_button(driver, By.XPATH, '//*[@id="login_box"]/div[2]/div[1]/form/div[1]/div[3]/div/span[2]')
        logging.info("Click the Agree option.\r")
        self._step_sleep(driver, "after_click_agree")
        if phone_code:
            self._click_button(driver, By.XPATH, '//*[@id="login_box"]/div[1]/div[1]/div[3]/span')
            input_elements = driver.find_elements(By.CLASS_NAME, "el-input__inner")
            input_elements[2].send_keys(self._username)
            logging.info(f"input_elements username : {self._username}\r")
            self._click_button(driver, By.XPATH, '//*[@id="login_box"]/div[2]/div[2]/form/div[1]/div[2]/div[2]/div/a')
            code = input("Input your phone verification code: ")
            input_elements[3].send_keys(code)
            logging.info(f"input_elements verification code: {code}.\r")
            # click login button
            self._click_button(driver, By.XPATH, '//*[@id="login_box"]/div[2]/div[2]/form/div[2]/div/button/span')
            self._step_sleep(driver, "after_submit_phone_code_login")
            logging.info("Click login button.\r")

            return True
        # 增加判空校验便于测试fallback
        elif self._password is not None and len(self._password) > 0:
            # input username and password
            input_elements = driver.find_elements(By.CLASS_NAME, "el-input__inner")
            input_elements[0].send_keys(self._username)
            logging.info(f"input_elements username : {self._username}\r")
            input_elements[1].send_keys(self._password)
            logging.info(f"input_elements password : {self._password}\r")

            # click login button
            self._click_button(driver, By.CLASS_NAME, "el-button.el-button--primary")
            self._step_sleep(driver, "after_submit_password_login")
            logging.info("Click login button.\r")
            post_login_state = self._wait_for_post_password_login_state(driver)
            logging.info("Post password-login state: %s", post_login_state)
            if post_login_state == "captcha":
                captcha_info = self.tencent_captcha.get_info(driver)
                logging.info(
                    "Tencent captcha widget detected after password submit, mode=%s, prompt=%s.",
                    captcha_info.get("mode"),
                    captcha_info.get("prompt", ""),
                )
                self.tencent_captcha.capture_state(driver, "after_submit_password_login_tencent_captcha")
                if captcha_info.get("mode") == "point_click" and self.tencent_captcha.solve_point_click_captcha(driver):
                    return True
                if captcha_info.get("mode") == "slider":
                    for retry_times in range(1, self.RETRY_TIMES_LIMIT + 1):
                        if self._solve_slide_captcha(driver, retry_times, ".tencent-captcha-dy__slider-block"):
                            return True
                    logging.info("Tencent slider captcha solver did not complete login. Switch to QR-code login fallback.")
                    return self._fallback_login(driver)
                logging.info("Tencent captcha local solver did not complete login. Switch to QR-code login fallback.")
                return self._fallback_login(driver)
            if self._confirm_login_success(driver):
                return True
            if post_login_state == "error":
                error_message = self._get_error_message(driver, "//div[@class='errmsg-tip']//span")
                logging.info(
                    "Password login returned a page error without a usable session: %s. Switch to QR-code login fallback.",
                    error_message or "<empty>",
                )
                self._log_page_state(driver, "after_submit_password_login_error")
                try:
                    presence = self.tencent_captcha.get_presence_snapshot(driver)
                    presence_path = self._trace_dir() / "after_submit_password_login_error.tencent_presence.json.txt"
                    presence_path.write_text(
                        json.dumps(presence, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    logging.info("Saved Tencent presence snapshot to %s", presence_path)
                except Exception as exc:
                    logging.info("Failed to save Tencent presence snapshot: %s", exc)
                if self.tencent_captcha.has_captcha(driver):
                    self.tencent_captcha.capture_state(driver, "after_submit_password_login_error_tencent_captcha")
                return self._fallback_login(driver)
            if post_login_state == "unknown":
                logging.info("Password login result is still unknown after waiting. Capture page state before QR-code fallback.")
                self._log_page_state(driver, "after_submit_password_login_unknown")
            logging.info("Tencent captcha was not detected after password submit. Switch to QR-code login fallback.")
        return self._fallback_login(driver)

    def _get_error_message(self, driver, path) -> Optional[str]:
        """获取错误信息，如果不存在则返回 None"""
        # 关闭隐式等待
        driver.implicitly_wait(0)
        try:
            element = driver.find_element(By.XPATH, path)
            return element.text
        except Exception:
            return None
        finally:
            driver.implicitly_wait(self.DRIVER_IMPLICITY_WAIT_TIME)  # 恢复隐式等待

    def _fallback_login(self, driver) -> bool:
        """使用 fallback 登录"""
        fallback = os.getenv("LOGIN_FALLBACK")
        if fallback == 'qrcode':
            return self._qr_login(driver)
        return False

    def _qr_login(self, driver) -> bool:
        logging.info("qrcode login start")
        # 切换验证码
        element = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            EC.presence_of_element_located((By.CLASS_NAME, 'qr_code')))
        driver.execute_script("arguments[0].click();", element)
        logging.info("switch to qrcode mode")

        self._step_sleep(driver, "after_switch_to_qrcode_mode")
        # 获取登录二维码
        qrElement = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            EC.visibility_of_element_located((By.XPATH, "//div[@class='sweepCodePic']//img")))
        logging.info("find imgLogin element")

        img_src = qrElement.get_attribute('src')

        if img_src.startswith('data:image'):
            base64_data = img_src.split(',')[1]
            img_screenshot = base64.b64decode(base64_data)
        else:
          logging.info('qrcode img src not base64')
          img_screenshot = qrElement.screenshot_as_png

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        qr_code_path = DATA_DIR / "login_qr_code.png"
        with open(qr_code_path, "wb") as f:
            f.write(img_screenshot)
            logging.info("save qrcode to %s", qr_code_path)

        from notify import UrlLoginQrCodeNotify
        notifyFunc = UrlLoginQrCodeNotify()
        notify_sent = notifyFunc(img_screenshot)
        if notify_sent:
            logging.info("QRCode notification sent successfully.")
        else:
            logging.warning(
                "QRCode notification was not sent. Please use the local file at %s to scan.",
                qr_code_path,
            )
        for i in range(1, self.QR_CODE_LOGIN_WAIT_COUNT + 1):
            logging.info(f'qrcode check login wait[{self.QR_CODE_LOGIN_WAIT_TIME_INTERVAL_UNIT}] count[{i}]')
            time.sleep(self.QR_CODE_LOGIN_WAIT_TIME_INTERVAL_UNIT)
            if (driver.current_url != LOGIN_URL):
                logging.info("qrcode Login success")
                return True
            else:
                error = self._get_error_message(driver, "//div[@class='sweepCodePic']//div[@class='erwBg']//p")
                if error is not None:
                    logging.error(f'qrcode login error[{error}]')
                    if self.tencent_captcha.has_captcha(driver):
                        captcha_info = self.tencent_captcha.get_info(driver)
                        logging.info(
                            "Tencent captcha still visible during QR fallback, mode=%s, prompt=%s",
                            captcha_info.get("mode"),
                            captcha_info.get("prompt", ""),
                        )
                        self.tencent_captcha.capture_state(driver, "qrcode_login_error_tencent_captcha")
                    return False

        logging.warning("qrcode Login timeout")
        if self.tencent_captcha.has_captcha(driver):
            captcha_info = self.tencent_captcha.get_info(driver)
            logging.info(
                "Tencent captcha still visible after QR timeout, mode=%s, prompt=%s",
                captcha_info.get("mode"),
                captcha_info.get("prompt", ""),
            )
            self.tencent_captcha.capture_state(driver, "qrcode_login_timeout_tencent_captcha")

        return False

    def fetch(self):

        """main logic here"""

        driver = self._get_webdriver()
        ErrorWatcher.instance().set_driver(driver)

        self._step_sleep(driver, "after_webdriver_init")
        logging.info("Webdriver initialized.")
        updater = self.updater or SensorUpdater()

        session_restored = False
        try:
            if self._restore_session(driver):
                session_restored = True
                logging.info("Skip interactive login because a valid session was restored.")
            else:
                if os.getenv("DEBUG_MODE", "false").lower() == "true":
                    if self._login(driver,phone_code=True):
                        logging.info("login successed !")
                    else:
                        logging.info("login unsuccessed !")
                        raise Exception("login unsuccessed")
                else:
                    if self._login(driver):
                        logging.info("login successed !")
                    else:
                        logging.info("login unsuccessed !")
                        raise Exception("login unsuccessed")
        except Exception as e:
            logging.error(
                f"Webdriver quit abnormly, reason: {e}. {self.RETRY_TIMES_LIMIT} retry times left.")
            driver.quit()
            raise

        logging.info(f"Login successfully on {LOGIN_URL}")
        if not session_restored:
            self._save_session(driver)
        self._step_sleep(driver, "after_login_success")
        logging.info(f"Try to get the userid list")
        user_id_list = self._get_user_ids(driver)
        logging.info(f"Here are a total of {len(user_id_list)} userids, which are {user_id_list} among which {self.IGNORE_USER_ID} will be ignored.")
        self._step_sleep(driver, "after_get_user_ids")

        for userid_index, user_id in enumerate(user_id_list):
            try:
                if user_id in self.IGNORE_USER_ID:
                    logging.info(f"The user ID {user_id} will be ignored in user_id_list")
                    continue

                progress = updater.get_progress(user_id)
                should_open_balance_page = not (
                    self._is_progress_current(progress)
                    and self._has_completed_stage(progress, "balance")
                )

                if should_open_balance_page:
                    driver.get(BALANCE_URL)
                    self._log_page_state(driver, "after_open_balance_url")
                    self._step_sleep(driver, "after_open_balance_url")
                    current_userid = self._ensure_target_userid(driver, userid_index, expected_user_id=user_id)
                    self._step_sleep(driver, f"after_choose_balance_user_{userid_index}")
                    if current_userid in self.IGNORE_USER_ID:
                        logging.info(f"The user ID {current_userid} will be ignored in user_id_list")
                        continue
                else:
                    logging.info(
                        "Skip opening balance page for %s because today's progress already passed balance stage.",
                        user_id,
                    )

                (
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
                ) = self._get_all_data(driver, user_id, userid_index, updater)
                updater.update_one_userid(
                    user_id=user_id,
                    balance=balance,
                    last_daily_date=last_daily_date,
                    last_daily_usage=last_daily_usage,
                    yearly_charge=yearly_charge,
                    yearly_usage=yearly_usage,
                    month_charge=month_charge,
                    month_usage=month_usage,
                    last_daily_charge=last_daily_charge,
                    valley_usage=valley_usage,
                    flat_usage=flat_usage,
                    peak_usage=peak_usage,
                    tip_usage=tip_usage,
                )

                self._step_sleep(driver, f"after_update_user_state_{user_id}")
            except Exception as e:
                if userid_index != len(user_id_list) - 1:
                    logging.info(f"The current user {user_id} data fetching failed {e}, the next user data will be fetched.")
                else:
                    logging.info(f"The user {user_id} data fetching failed, {e}")
                    logging.info("Webdriver will quit after processing the user list.")
                continue

        driver.quit()


    def _get_current_userid(self, driver):
        try:
            label = driver.find_element(By.XPATH, "//*[contains(normalize-space(.), '用电户号')]").text or ""
            matches = re.findall(r"\b\d{13}\b", label)
            if matches:
                return matches[-1]
        except Exception:
            pass
        try:
            page_source = driver.page_source or ""
            match = re.search(r"用电户号[:：\s]*([0-9]{13})", page_source)
            if match:
                return match.group(1)
        except Exception:
            pass
        raise RuntimeError("current user id not found on page")

    def _ensure_target_userid(self, driver, userid_index, expected_user_id=None):
        try:
            current_userid = self._get_current_userid(driver)
            if expected_user_id and current_userid == expected_user_id:
                return current_userid
            if expected_user_id is None and userid_index == 0:
                return current_userid
        except Exception:
            current_userid = None

        self._choose_current_userid(driver, userid_index)
        return self._get_current_userid(driver)

    def _choose_current_userid(self, driver, userid_index):
        self.tencent_captcha.clear_overlay(driver)
        elements = driver.find_elements(By.CLASS_NAME, "button_confirm")
        if elements:
            self._click_button(driver, By.XPATH, f'''//*[@id="app"]/div/div[2]/div/div/div/div[2]/div[2]/div/button''')
        self._step_sleep(driver, f"after_user_confirm_dialog_{userid_index}")
        try:
            self._click_button(driver, By.XPATH, "//span[contains(normalize-space(.), '切换用户')]")
        except Exception:
            self._click_button(driver, By.CLASS_NAME, "el-input__suffix")
        self._step_sleep(driver, f"after_open_user_selector_{userid_index}")
        options = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            lambda d: [
                option
                for option in d.find_elements(
                    By.XPATH,
                    "//ul[contains(@class,'el-dropdown-menu')]//li"
                    " | //div[contains(@class,'el-select-dropdown')]//li",
                )
                if option.is_displayed()
                and "is-disabled" not in (option.get_attribute("class") or "")
                and "disabled" not in (option.get_attribute("class") or "")
            ]
        )
        if userid_index >= len(options):
            raise IndexError(
                f"user selector option index {userid_index} is out of range, available={len(options)}"
            )
        driver.execute_script("arguments[0].click();", options[userid_index])

    def _open_usage_page_for_user(self, driver, userid_index):
        driver.get(ELECTRIC_USAGE_URL)
        self._log_page_state(driver, f"after_open_usage_url_{userid_index}")
        self._step_sleep(driver, f"after_open_usage_url_{userid_index}")
        self._choose_current_userid(driver, userid_index)
        self._step_sleep(driver, f"after_choose_usage_user_{userid_index}")

    def _open_bill_summary_page(self, driver):
        driver.get(ELECTRIC_BILL_SUMMARY_URL)
        self._log_page_state(driver, "after_open_bill_summary_url")
        self._step_sleep(driver, "after_open_bill_summary_url")
        WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            EC.visibility_of_element_located((By.XPATH, "//div[contains(@class,'billContent_bill')]"))
        )

    def _get_bill_available_years(self, driver):
        years = []
        year_nodes = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            EC.visibility_of_all_elements_located(
                (By.XPATH, "//div[contains(@class,'billList_timeSelection')]//div[contains(@class,'content_year')]/span")
            )
        )
        for option in year_nodes:
            try:
                years.append(int(option.text.strip().replace("年", "")))
            except (TypeError, ValueError):
                continue
        return sorted(set(years), reverse=True)

    def _select_bill_year(self, driver, target_year: int) -> bool:
        target_year = int(target_year)
        try:
            active_year = driver.find_element(
                By.XPATH,
                "//div[contains(@class,'billList_timeSelection')]//div[contains(@class,'content_sleectYear')]/span",
            ).text.strip()
            if active_year == f"{target_year}年":
                return True

            option = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        f"//div[contains(@class,'billList_timeSelection')]//div[contains(@class,'content_year')]/span[normalize-space()='{target_year}年']",
                    )
                )
            )
            driver.execute_script("arguments[0].click();", option)
            self._step_sleep(driver, f"after_select_bill_year_{target_year}")
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                lambda d: d.find_element(
                    By.XPATH,
                    "//div[contains(@class,'billList_timeSelection')]//div[contains(@class,'content_sleectYear')]/span",
                ).text.strip()
                == f"{target_year}年"
            )
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.visibility_of_element_located((By.XPATH, "//div[contains(@class,'billContent_bill')]"))
            )
            return True
        except Exception as exc:
            logging.warning("Failed to switch bill year to %s: %s", target_year, exc)
            return False

    def _expand_bill_summary(self, driver):
        for _ in range(6):
            buttons = driver.find_elements(By.XPATH, "//div[contains(@class,'content_button')]//*[contains(text(),'查看更多')]")
            if not buttons:
                return
            previous_count = len(driver.find_elements(By.XPATH, "//div[contains(@class,'billContent_bill')]"))
            driver.execute_script("arguments[0].click();", buttons[0])
            self._step_sleep(driver, "after_expand_bill_summary")
            current_count = len(driver.find_elements(By.XPATH, "//div[contains(@class,'billContent_bill')]"))
            if current_count <= previous_count:
                return

    def _parse_bill_month_key(self, bill_time_text: str):
        match = re.search(r"(\d{4})/(\d{2})/\d{2}", str(bill_time_text).strip())
        if not match:
            return None
        return f"{match.group(1)}-{match.group(2)}"

    def _get_visible_bill_month_keys(self, driver):
        month_keys = []
        month_nodes = driver.find_elements(By.XPATH, "//div[contains(@class,'bill_time')]/span[1]")
        for node in month_nodes:
            month_key = self._parse_bill_month_key(node.text)
            if month_key:
                month_keys.append(month_key)
        return month_keys

    def _row_has_nonzero_tou(self, row):
        if not row:
            return False
        return any(float(row.get(field, 0.0) or 0.0) > 0 for field in ("valley_usage", "flat_usage", "peak_usage", "tip_usage"))

    def _monthly_tou_needs_sync(self, month_key: str) -> bool:
        existing = self.db.get_period_row("monthly_usage", "month", month_key)
        return not self._row_has_nonzero_tou(existing)

    def _open_bill_detail_by_index(self, driver, bill_index: int):
        month_rows = driver.find_elements(By.XPATH, "//div[contains(@class,'billList_content')]")
        if bill_index >= len(month_rows):
            return False
        arrow = month_rows[bill_index].find_element(By.XPATH, ".//img[contains(@class,'back_right')]")
        driver.execute_script("arguments[0].click();", arrow)
        self._step_sleep(driver, f"after_open_bill_detail_{bill_index}")
        WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
            EC.visibility_of_element_located((By.XPATH, "//div[contains(@class,'billInfo_cycle')]"))
        )
        return True

    def _parse_monthly_bill_detail(self, driver):
        try:
            cycle_text = driver.find_element(By.XPATH, "//div[contains(@class,'billInfo_cycle')]").text
            month_key = self._parse_bill_month_key(cycle_text)
            if month_key is None:
                return None

            total_usage = None
            try:
                total_usage_text = driver.find_element(
                    By.XPATH,
                    "//span[contains(text(),'正向有功(总)')]/ancestor::div[contains(@class,'item_item')][1]/span[contains(@class,'thisReadPq')]",
                ).text
                total_usage = float(total_usage_text.strip())
            except Exception:
                total_usage = None

            tou_values = {
                "valley_usage": 0.0,
                "flat_usage": 0.0,
                "peak_usage": 0.0,
                "tip_usage": 0.0,
            }
            tou_items = driver.find_elements(
                By.XPATH,
                "//div[contains(@class,'wrap_pvQtyJm')]//div[contains(@class,'right_top')]//div[contains(@class,'top_item')]",
            )
            for item in tou_items:
                label = item.find_element(By.XPATH, ".//span[contains(@class,'name')]").text.strip()
                value_text = item.find_element(By.XPATH, ".//div[contains(@class,'item_right')]/span").text.strip()
                value = float(value_text or 0)
                if "低谷" in label or "谷" in label:
                    tou_values["valley_usage"] = value
                elif "平" in label:
                    tou_values["flat_usage"] = value
                elif "峰" in label:
                    tou_values["peak_usage"] = value
                elif "尖" in label:
                    tou_values["tip_usage"] = value

            if total_usage is None:
                total_usage = round(sum(tou_values.values()), 2)

            total_charge = None
            matched_charge_count = 0
            charge_items = driver.find_elements(
                By.XPATH,
                "//div[contains(@class,'wrap_electricChargeJm')]//div[contains(@class,'prcGroup_amtGroup')]//div[contains(@class,'amt_item')]",
            )
            for item in charge_items:
                spans = item.find_elements(By.XPATH, "./span")
                if len(spans) < 4:
                    continue
                label = spans[0].text.strip()
                amount_text = spans[3].text.strip()
                amount = float(amount_text or 0)
                if "峰" in label or "平" in label or "谷" in label or "尖" in label:
                    total_charge = (total_charge or 0.0) + amount
                    matched_charge_count += 1
            if matched_charge_count:
                total_charge = round(total_charge or 0.0, 2)

            return {
                "month": month_key,
                "total_usage": total_usage,
                "total_charge": total_charge,
                **tou_values,
            }
        except Exception as exc:
            logging.warning("Failed to parse monthly bill detail: %s", exc)
            return None

    def _sync_monthly_bill_tou(self, driver, user_id: str):
        if self.db is None:
            return [], False
        if not self.db.connect_user_db(user_id):
            return [], False
        rows = []
        touched_years = set()
        verified = False
        try:
            self._open_bill_summary_page(driver)
            available_years = self._get_bill_available_years(driver)
            current_year = datetime.now().year
            current_month = datetime.now().month
            target_years = [year for year in available_years if year == current_year]
            if current_month <= 2 and (current_year - 1) in available_years:
                target_years.append(current_year - 1)

            for target_year in target_years:
                if not self._select_bill_year(driver, target_year):
                    continue
                verified = True

                existing_year = self.db.get_period_row("yearly_usage", "year", str(target_year))
                needs_deep_sync = not self._row_has_nonzero_tou(existing_year)

                visible_months = self._get_visible_bill_month_keys(driver)
                pending_months = [month_key for month_key in visible_months if self._monthly_tou_needs_sync(month_key)]

                if needs_deep_sync:
                    self._expand_bill_summary(driver)
                    visible_months = self._get_visible_bill_month_keys(driver)
                    pending_months = [month_key for month_key in visible_months if self._monthly_tou_needs_sync(month_key)]

                if not pending_months:
                    logging.info("Monthly bill TOU is already complete for visible months in %s.", target_year)
                    continue

                for bill_index, month_key in enumerate(visible_months):
                    if month_key not in pending_months:
                        continue
                    if not self._open_bill_detail_by_index(driver, bill_index):
                        continue
                    detail = self._parse_monthly_bill_detail(driver)
                    if detail is not None:
                        rows.append(detail)
                    driver.back()
                    self._step_sleep(driver, f"after_return_bill_summary_{target_year}_{bill_index}")
                    WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                        EC.visibility_of_element_located((By.XPATH, "//div[contains(@class,'billContent_bill')]"))
                    )
                    if needs_deep_sync:
                        self._expand_bill_summary(driver)

            for row in rows:
                existing = self.db.get_period_row("monthly_usage", "month", row["month"]) or {}
                self.db.insert_monthly_data(
                    {
                        "month": row["month"],
                        "total_usage": row.get("total_usage") if row.get("total_usage") is not None else existing.get("total_usage", 0.0),
                        "total_charge": row.get("total_charge") if row.get("total_charge") is not None else existing.get("total_charge"),
                        "valley_usage": row.get("valley_usage", 0.0),
                        "flat_usage": row.get("flat_usage", 0.0),
                        "peak_usage": row.get("peak_usage", 0.0),
                        "tip_usage": row.get("tip_usage", 0.0),
                    }
                )
                touched_years.add(row["month"][:4])

            for year in sorted(touched_years):
                self.db.sync_yearly_from_monthly(year)
        finally:
            self.db.close_connect()

        return rows, verified

    def _select_usage_year(self, driver, target_year: int) -> bool:
        target_year = int(target_year)
        input_xpath = '//*[@id="pane-first"]/div[1]/div/div[1]/div/div/input'
        try:
            year_input = driver.find_element(By.XPATH, input_xpath)
            current_value = (year_input.get_attribute("value") or "").strip()
            if current_value == str(target_year):
                return True

            self._click_button(driver, By.XPATH, input_xpath)
            self._step_sleep(driver, f"after_open_usage_year_selector_{target_year}")
            option = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.element_to_be_clickable((By.XPATH, f"//span[text() = '{target_year}']"))
            )
            driver.execute_script("arguments[0].click();", option)
            self._step_sleep(driver, f"after_select_usage_year_{target_year}")
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                lambda d: (d.find_element(By.XPATH, input_xpath).get_attribute("value") or "").strip() == str(target_year)
            )
            return True
        except Exception as exc:
            logging.warning("Failed to switch usage year to %s: %s", target_year, exc)
            return False

    def _get_all_data(self, driver, user_id, userid_index, updater: SensorUpdater):
        progress = updater.get_progress(user_id)
        cached = updater.get_cached_user_data(user_id)
        if not self._is_progress_current(progress):
            updater.update_progress_stage(user_id, "none", fetch_date=self._progress_date())
            progress = updater.get_progress(user_id)
            cached = updater.get_cached_user_data(user_id)

        balance = cached.get("balance")
        if self._has_completed_stage(progress, "balance"):
            logging.info("Skip balance fetch for %s because today's progress already exists.", user_id)
        else:
            balance = self._get_electric_balance(driver)
            if (balance is None):
                logging.error(f"Get electricity charge balance for {user_id} failed, Pass.")
            else:
                logging.info(
                    f"Get electricity charge balance for {user_id} successfully, balance is {balance} CNY.")
                updater.save_partial_data(user_id, balance=balance)
                updater.update_progress_stage(user_id, "balance", fetch_date=self._progress_date())
                progress = updater.get_progress(user_id)
        #time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
        # swithc to electricity usage page
        driver.get(ELECTRIC_USAGE_URL)
        self._log_page_state(driver, f"after_open_usage_url_for_{user_id}")
        self._step_sleep(driver, f"after_open_usage_url_for_{user_id}")
        self._ensure_target_userid(driver, userid_index, expected_user_id=user_id)
        self._step_sleep(driver, f"after_choose_usage_user_for_{user_id}")
        # get data for each user id
        yearly_usage = cached.get("yearly_usage")
        yearly_charge = cached.get("yearly_charge")
        if self._has_completed_stage(progress, "yearly"):
            logging.info("Skip yearly fetch for %s because today's progress already exists.", user_id)
        else:
            yearly_usage, yearly_charge = self._get_yearly_data(driver)

            if yearly_usage is None:
                logging.error(f"Get year power usage for {user_id} failed, pass")
            else:
                logging.info(
                    f"Get year power usage for {user_id} successfully, usage is {yearly_usage} kwh")
            if yearly_charge is None:
                logging.error(f"Get year power charge for {user_id} failed, pass")
            else:
                logging.info(
                    f"Get year power charge for {user_id} successfully, yealrly charge is {yearly_charge} CNY")
            updater.save_partial_data(user_id, yearly_usage=yearly_usage, yearly_charge=yearly_charge)
            updater.update_progress_stage(user_id, "yearly", fetch_date=self._progress_date())
            progress = updater.get_progress(user_id)

        # 按月获取数据
        month = None
        month_usage = None
        month_charge = None
        if self._has_completed_stage(progress, "monthly"):
            logging.info("Skip monthly fetch for %s because today's progress already exists.", user_id)
            if cached.get("month_usage") is not None:
                month_usage = [cached.get("month_usage")]
            if cached.get("month_charge") is not None:
                month_charge = [cached.get("month_charge")]
        else:
            month, month_usage, month_charge = self._get_month_usage(driver)
            if month is None:
                logging.error(f"Get month power usage for {user_id} failed, pass")
            else:
                for m in range(len(month)):
                    logging.info(f"Get month power charge for {user_id} successfully, {month[m]} usage is {month_usage[m]} KWh, charge is {month_charge[m]} CNY.")
                updater.save_partial_data(
                    user_id,
                    month_usage=month_usage[-1] if month_usage else None,
                    month_charge=month_charge[-1] if month_charge else None,
                )
                updater.update_progress_stage(user_id, "monthly", fetch_date=self._progress_date())
                progress = updater.get_progress(user_id)
        # get yesterday usage
        last_daily_date = cached.get("last_daily_date")
        last_daily_usage = cached.get("last_daily_usage")
        if self._has_completed_stage(progress, "daily"):
            logging.info("Skip daily fetch for %s because today's progress already exists.", user_id)
        else:
            last_daily_date, last_daily_usage = self._get_yesterday_usage(driver)
            if last_daily_usage is None:
                logging.error(f"Get daily power consumption for {user_id} failed, pass")
            else:
                logging.info(
                    f"Get daily power consumption for {user_id} successfully, , {last_daily_date} usage is {last_daily_usage} kwh.")
                updater.save_partial_data(
                    user_id,
                    last_daily_date=last_daily_date,
                    last_daily_usage=last_daily_usage,
                )
                updater.update_progress_stage(user_id, "daily", fetch_date=self._progress_date())
                progress = updater.get_progress(user_id)
        valley_usage = cached.get("valley_usage")
        flat_usage = cached.get("flat_usage")
        peak_usage = cached.get("peak_usage")
        tip_usage = cached.get("tip_usage")
        daily_tou_map = {}
        if self._has_completed_stage(progress, "tou"):
            logging.info("Skip TOU fetch for %s because today's progress already exists.", user_id)
        else:
            daily_tou_map = self._get_recent_daily_usage_breakdown_map(driver, limit_days=7)
            latest_tou = daily_tou_map.get(last_daily_date) if last_daily_date else None
            if latest_tou:
                valley_usage = latest_tou.get("valley_usage")
                flat_usage = latest_tou.get("flat_usage")
                peak_usage = latest_tou.get("peak_usage")
                tip_usage = latest_tou.get("tip_usage")
            else:
                valley_usage, flat_usage, peak_usage, tip_usage = self._get_latest_daily_usage_breakdown(driver)
                if last_daily_date and any(value is not None for value in (valley_usage, flat_usage, peak_usage, tip_usage)):
                    daily_tou_map[last_daily_date] = {
                        "valley_usage": valley_usage or 0.0,
                        "flat_usage": flat_usage or 0.0,
                        "peak_usage": peak_usage or 0.0,
                        "tip_usage": tip_usage or 0.0,
                    }

            if daily_tou_map or any(value is not None for value in (valley_usage, flat_usage, peak_usage, tip_usage)):
                logging.info(
                    f"Get recent time-of-use power usage for {user_id} successfully, latest valley={valley_usage} KWh, flat={flat_usage} KWh, peak={peak_usage} KWh, tip={tip_usage} KWh, days={len(daily_tou_map)}."
                )
                updater.save_partial_data(
                    user_id,
                    valley_usage=valley_usage,
                    flat_usage=flat_usage,
                    peak_usage=peak_usage,
                    tip_usage=tip_usage,
                )
                updater.update_progress_stage(user_id, "tou", fetch_date=self._progress_date())
                progress = updater.get_progress(user_id)
            else:
                logging.error(f"Get latest time-of-use power usage for {user_id} failed, pass")

        last_daily_charge = None

        # 新增储存用电量
        if self.db is not None:
            # 将数据存储到数据库
            logging.info(f"db is {self.db_type}, we will store the data to the database.")
            # 按天获取数据 7天/30天
            date, usages = self._get_daily_usage_data(driver)
            last_daily_charge = self._save_user_data(
                user_id,
                last_daily_date,
                last_daily_usage,
                last_daily_charge,
                date,
                usages,
                month,
                month_usage,
                month_charge,
                yearly_charge,
                yearly_usage,
                valley_usage,
                flat_usage,
                peak_usage,
                tip_usage,
                daily_tou_map,
            )
            updater.save_partial_data(user_id, last_daily_charge=last_daily_charge)
            updater.update_progress_stage(user_id, "persist", fetch_date=self._progress_date())
            progress = updater.get_progress(user_id)
        else:
            logging.info("db is None, we will not store the data to the database.")

        if self.db is not None:
            if self._has_completed_stage(progress, "billing"):
                logging.info("Skip monthly billing TOU fetch for %s because today's progress already exists.", user_id)
            else:
                bill_rows, bill_verified = self._sync_monthly_bill_tou(driver, user_id)
                if bill_rows:
                    months = ", ".join(row["month"] for row in bill_rows)
                    logging.info("Synced monthly bill TOU for %s: %s", user_id, months)
                elif bill_verified:
                    logging.info("Monthly bill TOU check completed for %s with no new data.", user_id)
                else:
                    logging.warning("Monthly bill TOU check did not complete for %s", user_id)
                if bill_verified:
                    updater.update_progress_stage(user_id, "billing", fetch_date=self._progress_date())
                    progress = updater.get_progress(user_id)

        if self.db is None or self._has_completed_stage(progress, "billing"):
            updater.update_progress_stage(user_id, "complete", fetch_date=self._progress_date())

        if month_charge:
            month_charge = month_charge[-1]
        else:
            month_charge = None
        if month_usage:
            month_usage = month_usage[-1]
        else:
            month_usage = None

        return (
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

    def _get_user_ids(self, driver):
        try:
            def has_session_expired_modal():
                try:
                    modal_text = driver.execute_script(
                        """
                        const modal = document.querySelector('.el-message-box__wrapper');
                        if (!modal) return '';
                        return (modal.innerText || modal.textContent || '').trim();
                        """
                    )
                    if modal_text and ("登录已过期" in modal_text or "重新登录" in modal_text):
                        return True
                except Exception:
                    pass
                try:
                    body_text = driver.find_element(By.TAG_NAME, "body").text or ""
                    if "登录已过期" in body_text or "重新登录" in body_text:
                        return True
                except Exception:
                    pass
                return False

            def relogin_after_session_expired():
                logging.info("Detected expired session on my page, relogin and retry user list parsing.")
                try:
                    confirm_button = WebDriverWait(driver, 5).until(
                        EC.element_to_be_clickable(
                            (
                                By.XPATH,
                                "//div[contains(@class,'el-message-box__wrapper')]//button[contains(@class,'el-button--primary')]",
                            )
                        )
                    )
                    driver.execute_script("arguments[0].click();", confirm_button)
                except Exception:
                    pass
                self.tencent_captcha.clear_overlay(driver)
                driver.get(LOGIN_URL)
                self._log_page_state(driver, "after_reopen_login_for_user_ids")
                self._step_sleep(driver, "after_reopen_login_for_user_ids")
                debug_phone_code = os.getenv("DEBUG_MODE", "false").lower() == "true"
                if not self._login(driver, phone_code=debug_phone_code):
                    raise RuntimeError("relogin failed after session expired")
                self._step_sleep(driver, "after_relogin_for_user_ids")

            def read_current_userid():
                try:
                    label = driver.find_element(
                        By.XPATH,
                        "//*[contains(normalize-space(.), '用电户号')]",
                    ).text or ""
                    matches = re.findall(r"\b\d{13}\b", label)
                    if matches:
                        return matches[-1]
                except Exception:
                    pass
                try:
                    page_source = driver.page_source or ""
                    match = re.search(r"用电户号[:：\s]*([0-9]{13})", page_source)
                    if match:
                        return match.group(1)
                except Exception:
                    pass
                return None

            def open_user_selector():
                trigger = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                    EC.element_to_be_clickable(
                        (
                            By.XPATH,
                            "//span[contains(normalize-space(.), '切换用户')]"
                            " | //div[contains(@class,'houseNum')]//div[contains(@class,'el-select')]//span[contains(@class,'el-input__suffix')]"
                            " | //div[contains(@class,'houseNum')]//span[contains(normalize-space(.), '切换用户')]",
                        )
                    )
                )
                driver.execute_script("arguments[0].click();", trigger)
                self._step_sleep(driver, "after_open_user_dropdown")
                options = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                    lambda d: next(
                        (
                            visible_options
                            for visible_options in [
                                [
                                    option
                                    for option in d.find_elements(
                                        By.XPATH,
                                        "//ul[contains(@class,'el-dropdown-menu')]//li"
                                        " | //div[contains(@class,'el-select-dropdown')]//li",
                                    )
                                    if option.is_displayed()
                                    and "is-disabled" not in (option.get_attribute("class") or "")
                                    and "disabled" not in (option.get_attribute("class") or "")
                                ]
                            ]
                            if visible_options
                        ),
                        None,
                    )
                )
                return options

            def get_visible_user_options():
                return [
                    option
                    for option in driver.find_elements(
                        By.XPATH,
                        "//ul[contains(@class,'el-dropdown-menu')]//li"
                        " | //div[contains(@class,'el-select-dropdown')]//li",
                    )
                    if option.is_displayed()
                    and "is-disabled" not in (option.get_attribute("class") or "")
                    and "disabled" not in (option.get_attribute("class") or "")
                ]

            def open_my_page():
                current_url = driver.current_url or ""
                if not current_url.startswith(HOME_URL):
                    driver.get(HOME_URL)
                    self._log_page_state(driver, "after_open_home_before_my")
                    self._step_sleep(driver, "after_open_home_before_my")
                my_entry = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                    EC.element_to_be_clickable(
                        (
                            By.XPATH,
                            "//ul[@id='column_top']//span[contains(normalize-space(.), '我的')]",
                        )
                    )
                )
                driver.execute_script("arguments[0].click();", my_entry)
                self._step_sleep(driver, "after_click_my_page")
                if has_session_expired_modal():
                    relogin_after_session_expired()
                    if not (driver.current_url or "").startswith(HOME_URL):
                        driver.get(HOME_URL)
                        self._log_page_state(driver, "after_relogin_open_home")
                        self._step_sleep(driver, "after_relogin_open_home")
                    my_entry = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                        EC.element_to_be_clickable(
                            (
                                By.XPATH,
                                "//ul[@id='column_top']//span[contains(normalize-space(.), '我的')]",
                            )
                        )
                    )
                    driver.execute_script("arguments[0].click();", my_entry)
                    self._step_sleep(driver, "after_reclick_my_page")
                WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                    lambda d: bool(d.find_elements(By.XPATH, "//span[contains(normalize-space(.), '切换用户')]"))
                    or bool(d.find_elements(By.XPATH, "//*[contains(normalize-space(.), '用电户号')]"))
                    or (d.current_url or "").startswith(BALANCE_URL)
                    or has_session_expired_modal()
                )
                if has_session_expired_modal():
                    raise RuntimeError("session expired while opening my page")
                self._log_page_state(driver, "after_open_my_page")

            open_my_page()
            self.tencent_captcha.clear_overlay(driver)
            # 刷新网页
            driver.refresh()
            self._step_sleep(driver, "after_refresh_user_list_page")
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                lambda d: not (d.current_url or "").startswith(LOGIN_URL)
            )
            self.tencent_captcha.clear_overlay(driver)
            current_userid = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                lambda d: read_current_userid()
            )
            userid_list = [current_userid] if current_userid else []

            options = open_user_selector()
            self._step_sleep(driver, "after_user_dropdown_visible")
            option_count = len(options)
            self._step_sleep(driver, "after_user_dropdown_text_ready")
            if option_count <= 1:
                logging.info("Only one visible account was found on the my page, using current user id.")
                return userid_list

            for option_index in range(option_count):
                open_user_selector()
                options = get_visible_user_options()
                if option_index >= len(options):
                    break
                driver.execute_script("arguments[0].click();", options[option_index])
                self._step_sleep(driver, f"after_probe_user_option_{option_index}")
                probed_userid = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                    lambda d: read_current_userid()
                )
                if probed_userid and probed_userid not in userid_list:
                    userid_list.append(probed_userid)
            if not userid_list:
                raise RuntimeError("no user ids were parsed from balance page")
            return userid_list
        except Exception as e:
            self._log_page_state(driver, "get_user_ids_failed")
            raise RuntimeError(f"get user_id list failed: {e}") from e

    def _get_electric_balance(self, driver):
        try:
            try:
                # 定位是否有"应交金额"标题（确认是后缴费账户）
                title_text = driver.find_element(By.XPATH, "//p[contains(@class, 'balance_title') and contains(text(), '应交金额')]").text
                if "应交金额" in title_text:
                    # 后缴费账户：需要查找"账户余额"，而不是"应交金额"
                    # 查找包含"账户余额"的balance_title元素，然后获取其内部的金额
                    balance_content = driver.find_element(By.XPATH, "//p[contains(@class, 'balance_title') and contains(text(), '账户余额')]")
                    # 提取数字部分
                    balance_text = re.sub(r'[^\d.]', '', balance_content.text)
                    if balance_text:
                        return float(balance_text)
            except Exception as e:
                # 后缴费账户解析失败，继续尝试预缴费账户逻辑
                pass

            # 2. 预缴费账户的"账户余额"（原逻辑）
            balance_text = driver.find_element(By.CLASS_NAME, "cff8").text
            balance = balance_text.replace("元", "")
            if "欠费" in balance_text:
                return -float(balance)
            else:
                return float(balance)
        except Exception as e:
            logging.error(f"Failed to get balance: {e}")
            return None

    def _get_yearly_data(self, driver, target_year=None):

        try:
            self._click_button(driver, By.XPATH, "//div[@class='el-tabs__nav is-top']/div[@id='tab-first']")
            self._step_sleep(driver, "after_open_yearly_tab")
            desired_year = target_year
            if desired_year is None and datetime.now().month == 1:
                desired_year = datetime.now().year - 1
            if desired_year is not None and not self._select_usage_year(driver, desired_year):
                return None, None
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.visibility_of_element_located((By.XPATH, "//*[@id='pane-first']//ul[contains(@class,'total')]"))
            )
        except Exception as e:
            logging.error(f"The yearly data get failed : {e}")
            return None, None

        # get data
        try:
            yearly_usage = driver.find_element(By.XPATH, "//*[@id='pane-first']//ul[contains(@class,'total')]/li[1]/span").text
        except Exception as e:
            logging.error(f"The yearly_usage data get failed : {e}")
            yearly_usage = None

        try:
            yearly_charge = driver.find_element(By.XPATH, "//*[@id='pane-first']//ul[contains(@class,'total')]/li[2]/span").text
        except Exception as e:
            logging.error(f"The yearly_charge data get failed : {e}")
            yearly_charge = None

        return yearly_usage, yearly_charge

    def _get_yesterday_usage(self, driver):
        """获取最近一次用电量"""
        try:
            # 点击日用电量
            self._click_button(driver, By.XPATH, "//div[@class='el-tabs__nav is-top']/div[@id='tab-second']")
            self._step_sleep(driver, "after_open_daily_tab_for_yesterday")
            # wait for data displayed
            usage_element = driver.find_element(By.XPATH,
                                                "//div[@class='el-tab-pane dayd']//div[@class='el-table__body-wrapper is-scrolling-none']/table/tbody/tr[1]/td[2]/div")
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.visibility_of(usage_element)) # 等待用电量出现

            # 增加是哪一天
            date_element = driver.find_element(By.XPATH,
                                                "//div[@class='el-tab-pane dayd']//div[@class='el-table__body-wrapper is-scrolling-none']/table/tbody/tr[1]/td[1]/div")
            last_daily_date = date_element.text # 获取最近一次用电量的日期
            return last_daily_date, float(usage_element.text)
        except Exception as e:
            logging.error(f"The yesterday data get failed : {e}")
            return None, None

    def _get_latest_daily_usage_breakdown(self, driver):
        """获取最近一天的谷平峰尖用电量"""
        selectors = (
            ".//p[.//text()[contains(.,'谷用电')]]//span[contains(@class,'num')]",
            ".//p[.//text()[contains(.,'平用电')]]//span[contains(@class,'num')]",
            ".//p[.//text()[contains(.,'峰用电')]]//span[contains(@class,'num')]",
            ".//p[.//text()[contains(.,'尖用电')]]//span[contains(@class,'num')]",
        )
        try:
            self._click_button(driver, By.XPATH, "//div[@class='el-tabs__nav is-top']/div[@id='tab-second']")
            self._step_sleep(driver, "after_open_daily_tab_for_tou_breakdown")
            expand_icon = driver.find_element(
                By.XPATH,
                "//div[@class='el-tab-pane dayd']//div[contains(@class,'el-table__body-wrapper')]//table/tbody/tr[1]//div[contains(@class,'el-table__expand-icon')]",
            )
            if "el-table__expand-icon--expanded" not in (expand_icon.get_attribute("class") or ""):
                driver.execute_script("arguments[0].click();", expand_icon)
            expanded_cell = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.visibility_of_element_located(
                    (
                        By.XPATH,
                        "//div[@class='el-tab-pane dayd']//table/tbody/tr[1]/following-sibling::tr[1]//td[contains(@class,'el-table__expanded-cell')]",
                    )
                )
            )
            values = []
            for selector in selectors:
                values.append(float(expanded_cell.find_element(By.XPATH, selector).text.strip()))
            return tuple(values)
        except Exception as e:
            logging.error(f"The latest daily usage breakdown data get failed : {e}")
            return None, None, None, None

    def _get_recent_daily_usage_breakdown_map(self, driver, limit_days=7):
        """获取最近 N 天逐天谷平峰尖用电量，返回 {date: {...}}。"""
        selectors = {
            "valley_usage": ".//p[.//text()[contains(.,'谷用电')]]//span[contains(@class,'num')]",
            "flat_usage": ".//p[.//text()[contains(.,'平用电')]]//span[contains(@class,'num')]",
            "peak_usage": ".//p[.//text()[contains(.,'峰用电')]]//span[contains(@class,'num')]",
            "tip_usage": ".//p[.//text()[contains(.,'尖用电')]]//span[contains(@class,'num')]",
        }
        daily_tou_map = {}
        try:
            self._click_button(driver, By.XPATH, "//div[@class='el-tabs__nav is-top']/div[@id='tab-second']")
            self._step_sleep(driver, "after_open_daily_tab_for_recent_tou_breakdown")
            if not self._set_daily_retention_days(driver, retention_days=7):
                return daily_tou_map

            data_rows = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.presence_of_all_elements_located(
                    (
                        By.XPATH,
                        "//*[@id='pane-second']//div[contains(@class,'el-table__body-wrapper')]//table/tbody/tr[./td[1]/div and ./td[2]/div]",
                    )
                )
            )
            for row in data_rows[:limit_days]:
                row_date = (row.find_element(By.XPATH, "./td[1]/div").text or "").strip()
                if not row_date:
                    continue
                expand_icon = row.find_element(By.XPATH, ".//div[contains(@class,'el-table__expand-icon')]")
                if "el-table__expand-icon--expanded" not in (expand_icon.get_attribute("class") or ""):
                    driver.execute_script("arguments[0].click();", expand_icon)

                expanded_cell = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                    EC.visibility_of_element_located(
                        (
                            By.XPATH,
                            f"//*[@id='pane-second']//div[contains(@class,'el-table__body-wrapper')]//table/tbody/tr[./td[1]/div and normalize-space(./td[1]/div)='{row_date}']/following-sibling::tr[1]//td[contains(@class,'el-table__expanded-cell')]",
                        )
                    )
                )
                values = {}
                for key, selector in selectors.items():
                    try:
                        values[key] = float(expanded_cell.find_element(By.XPATH, selector).text.strip())
                    except Exception:
                        values[key] = 0.0
                daily_tou_map[row_date] = values
            return daily_tou_map
        except Exception as e:
            logging.error(f"The recent daily usage breakdown data get failed : {e}")
            return daily_tou_map

    def _set_daily_retention_days(self, driver, retention_days=30) -> bool:
        self._click_button(driver, By.XPATH, "//div[@class='el-tabs__nav is-top']/div[@id='tab-second']")
        self._step_sleep(driver, "after_open_daily_tab_for_retention")
        try:
            if retention_days == 7:
                self._click_button(driver, By.XPATH, "//*[@id='pane-second']/div[1]/div/label[1]/span[1]")
            elif retention_days == 30:
                self._click_button(driver, By.XPATH, "//*[@id='pane-second']/div[1]/div/label[2]/span[1]")
            else:
                logging.error("Unsupported retention days value: %s", retention_days)
                return False
            self._step_sleep(driver, f"after_set_daily_retention_{retention_days}")
            return True
        except Exception as exc:
            logging.warning("Failed to switch daily retention days to %s: %s", retention_days, exc)
            return False

    def _extract_daily_usage_rows(self, driver):
        usage_element = driver.find_element(
            By.XPATH,
            "//div[@class='el-tab-pane dayd']//div[@class='el-table__body-wrapper is-scrolling-none']/table/tbody/tr[1]/td[2]/div",
        )
        WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.visibility_of(usage_element))

        days_element = driver.find_elements(
            By.XPATH,
            "//*[@id='pane-second']/div[2]/div[2]/div[1]/div[3]/table/tbody/tr",
        )
        date = []
        usages = []
        for row in days_element:
            cells = row.find_elements(By.XPATH, "./td")
            if len(cells) < 2:
                logging.debug("Skip non-data daily row, td count=%s, text=%s", len(cells), row.text)
                continue

            day_elements = row.find_elements(By.XPATH, "./td[1]/div")
            usage_elements = row.find_elements(By.XPATH, "./td[2]/div")
            if not day_elements or not usage_elements:
                logging.debug("Skip malformed daily row, text=%s", row.text)
                continue

            day = (day_elements[0].text or "").strip()
            usage = (usage_elements[0].text or "").strip()
            if day and usage:
                usages.append(usage)
                date.append(day)
        return date, usages

    def _get_month_usage(self, driver, target_year=None):
        """获取每月用电量"""

        try:
            self._click_button(driver, By.XPATH, "//div[@class='el-tabs__nav is-top']/div[@id='tab-first']")
            self._step_sleep(driver, "after_open_monthly_tab")
            desired_year = target_year
            if desired_year is None and datetime.now().month == 1:
                desired_year = datetime.now().year - 1
            if desired_year is not None and not self._select_usage_year(driver, desired_year):
                return None, None, None
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.visibility_of_element_located(
                    (By.XPATH, "//*[@id='pane-first']//div[contains(@class,'el-table__body-wrapper')]//table/tbody")
                )
            )
            month_element = driver.find_element(
                By.XPATH,
                "//*[@id='pane-first']//div[contains(@class,'el-table__body-wrapper')]//table/tbody",
            ).text
            month_element = month_element.split("\n")
            month_element = [x for x in month_element if x != "MAX"]
            if len(month_element) % 3 != 0:
                month_element = month_element[:-(len(month_element) % 3)]
            month_element = np.array(month_element).reshape(-1, 3)
            # 将每月的用电量保存为List
            month = []
            usage = []
            charge = []
            for i in range(len(month_element)):
                month.append(month_element[i][0])
                usage.append(month_element[i][1])
                charge.append(month_element[i][2])
            return month, usage, charge
        except Exception as e:
            logging.error(f"The month data get failed : {e}")
            return None,None,None

    # 增加获取每日用电量的函数
    def _get_daily_usage_data(self, driver):
        """储存指定天数的用电量"""
        retention_days = int(os.getenv("DATA_RETENTION_DAYS", 7))  # 默认值为7天
        if not self._set_daily_retention_days(driver, retention_days=retention_days):
            return
        return self._extract_daily_usage_rows(driver)

    def _normalize_month_value(self, raw_month, reference_year):
        month_text = str(raw_month).strip()
        full_match = re.search(r"(\d{4}-\d{2})", month_text)
        if full_match:
            return full_match.group(1)
        month_match = re.search(r"(\d{1,2})", month_text)
        if month_match and reference_year:
            return f"{reference_year}-{int(month_match.group(1)):02d}"
        return month_text

    def _calculate_latest_daily_charge(
        self,
        last_daily_date,
        valley_usage,
        flat_usage,
        peak_usage,
        tip_usage,
        month_usage_before,
    ):
        if last_daily_date is None:
            return None
        if all(value is None for value in (valley_usage, flat_usage, peak_usage, tip_usage)):
            return None

        daily_charge = self.tou_price_resolver.calculate_daily_charge(
            last_daily_date,
            valley_usage,
            flat_usage,
            peak_usage,
            tip_usage,
            month_usage_before,
        )
        if daily_charge is not None:
            logging.info(
                "Calculated daily TOU charge for %s: %.2f CNY",
                last_daily_date,
                daily_charge,
            )
        else:
            logging.info("No matching TOU tariff config found for %s", last_daily_date)
        return daily_charge

    def _save_user_data(
        self,
        user_id,
        last_daily_date,
        last_daily_usage,
        last_daily_charge,
        date,
        usages,
        month,
        month_usage,
        month_charge,
        yearly_charge,
        yearly_usage,
        valley_usage,
        flat_usage,
        peak_usage,
        tip_usage,
        daily_tou_map=None,
    ):
        if not self.db.connect_user_db(user_id):
            logging.info("The database creation failed and the data was not written correctly.")
            return last_daily_charge

        daily_tou_map = daily_tou_map or {}

        if date:
            for index in range(len(date)):
                existing_tou = self.db.get_daily_tou_values(date[index])
                row_tou = daily_tou_map.get(date[index], {})
                payload = {
                    'date': date[index],
                    'total_usage': float(usages[index]),
                    'total_charge': None,
                    'valley_usage': row_tou.get('valley_usage', existing_tou.get('valley_usage', 0.0)),
                    'flat_usage': row_tou.get('flat_usage', existing_tou.get('flat_usage', 0.0)),
                    'peak_usage': row_tou.get('peak_usage', existing_tou.get('peak_usage', 0.0)),
                    'tip_usage': row_tou.get('tip_usage', existing_tou.get('tip_usage', 0.0)),
                }
                if date[index] == last_daily_date:
                    payload.update(
                        {
                            'total_charge': last_daily_charge,
                            'valley_usage': valley_usage or 0,
                            'flat_usage': flat_usage or 0,
                            'peak_usage': peak_usage or 0,
                            'tip_usage': tip_usage or 0,
                        }
                    )
                try:
                    self.db.insert_daily_data(payload)
                    logging.info(
                        f"The electricity consumption of {usages[index]}KWh on {date[index]} has been successfully deposited into the database"
                    )
                except Exception as e:
                    logging.debug(
                        f"The electricity consumption of {date[index]} failed to save to the database: {str(e)}"
                    )
        elif last_daily_date and last_daily_usage is not None:
            self.db.insert_daily_data(
                {
                    'date': last_daily_date,
                    'total_usage': last_daily_usage,
                    'total_charge': last_daily_charge,
                    'valley_usage': valley_usage or 0,
                    'flat_usage': flat_usage or 0,
                    'peak_usage': peak_usage or 0,
                    'tip_usage': tip_usage or 0,
                }
            )

        if daily_tou_map:
            for row_date in sorted(daily_tou_map.keys()):
                tou_values = daily_tou_map[row_date]
                daily_row = self.db.get_period_row("daily_usage", "date", row_date)
                if not daily_row or daily_row.get("total_usage") is None:
                    continue
                month_usage_before = self.db.get_month_total_usage_before(row_date)
                row_charge = self.tou_price_resolver.calculate_daily_charge(
                    row_date,
                    tou_values.get("valley_usage"),
                    tou_values.get("flat_usage"),
                    tou_values.get("peak_usage"),
                    tou_values.get("tip_usage"),
                    month_usage_before,
                )
                self.db.insert_daily_data(
                    {
                        'date': row_date,
                        'total_usage': daily_row["total_usage"],
                        'total_charge': row_charge,
                        'valley_usage': tou_values.get('valley_usage', 0.0),
                        'flat_usage': tou_values.get('flat_usage', 0.0),
                        'peak_usage': tou_values.get('peak_usage', 0.0),
                        'tip_usage': tou_values.get('tip_usage', 0.0),
                    }
                )
                if row_date == last_daily_date:
                    last_daily_charge = row_charge
                    valley_usage = tou_values.get('valley_usage', 0.0)
                    flat_usage = tou_values.get('flat_usage', 0.0)
                    peak_usage = tou_values.get('peak_usage', 0.0)
                    tip_usage = tou_values.get('tip_usage', 0.0)
        else:
            month_usage_before = (
                self.db.get_month_total_usage_before(last_daily_date)
                if last_daily_date
                else 0.0
            )
            last_daily_charge = self._calculate_latest_daily_charge(
                last_daily_date,
                valley_usage,
                flat_usage,
                peak_usage,
                tip_usage,
                month_usage_before,
            )

            if last_daily_date and last_daily_usage is not None and last_daily_charge is not None:
                self.db.insert_daily_data(
                    {
                        'date': last_daily_date,
                        'total_usage': last_daily_usage,
                        'total_charge': last_daily_charge,
                        'valley_usage': valley_usage or 0,
                        'flat_usage': flat_usage or 0,
                        'peak_usage': peak_usage or 0,
                        'tip_usage': tip_usage or 0,
                    }
                )

        if month:
            reference_year = str(last_daily_date)[:4] if last_daily_date else datetime.now().strftime("%Y")
            for index in range(len(month)):
                try:
                    month_key = self._normalize_month_value(month[index], reference_year)
                    existing_tou = self.db.get_period_tou_values("monthly_usage", "month", month_key)
                    self.db.insert_monthly_data(
                        {
                            'month': month_key,
                            'total_usage': month_usage[index],
                            'total_charge': month_charge[index],
                            'valley_usage': existing_tou.get('valley_usage', 0.0),
                            'flat_usage': existing_tou.get('flat_usage', 0.0),
                            'peak_usage': existing_tou.get('peak_usage', 0.0),
                            'tip_usage': existing_tou.get('tip_usage', 0.0),
                        }
                    )
                except Exception as e:
                    logging.debug(
                        f"The electricity consumption of {month[index]} failed to save to the database: {str(e)}"
                    )

        current_month_key = str(last_daily_date)[:7] if last_daily_date else None
        if current_month_key:
            self.db.sync_monthly_from_daily(current_month_key)

        if yearly_usage is not None:
            year = None
            if last_daily_date:
                year = str(last_daily_date)[:4]
            elif month:
                year = str(month[0]).strip()[:4]
            else:
                year = datetime.now().strftime("%Y")
            existing_tou = self.db.get_period_tou_values("yearly_usage", "year", year)
            self.db.insert_yearly_data(
                {
                    'year': year,
                    'total_usage': yearly_usage,
                    'total_charge': yearly_charge,
                    'valley_usage': existing_tou.get('valley_usage', 0.0),
                    'flat_usage': existing_tou.get('flat_usage', 0.0),
                    'peak_usage': existing_tou.get('peak_usage', 0.0),
                    'tip_usage': existing_tou.get('tip_usage', 0.0),
                }
            )

        if current_month_key:
            self.db.sync_yearly_from_monthly(current_month_key[:4])
        elif month:
            for month_value in month:
                normalized_month = self._normalize_month_value(month_value, datetime.now().strftime("%Y"))
                self.db.sync_yearly_from_monthly(normalized_month[:4])

        self.db.close_connect()
        return last_daily_charge
