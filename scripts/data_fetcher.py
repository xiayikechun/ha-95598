import logging
import os
import re
import time
import inspect
import json

import random
import base64
from datetime import datetime
from datetime import timedelta
from selenium import webdriver
from selenium.webdriver import ActionChains
from selenium.webdriver.edge.service import Service as EdgeService
from webdriver_manager.microsoft import EdgeChromiumDriverManager
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.wait import WebDriverWait
from sensor_updator import SensorUpdator
from error_watcher import ErrorWatcher
from typing import Optional

from const import *

import numpy as np
# import cv2
from io import BytesIO
from pathlib import Path
from PIL import Image
from onnx import ONNX
import platform
from tou_price import TimeOfUsePriceResolver


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"


def base64_to_PLI(base64_str: str):
    base64_data = re.sub('^data:image/.+;base64,', '', base64_str)
    byte_data = base64.b64decode(base64_data)
    image_data = BytesIO(byte_data)
    img = Image.open(image_data)
    return img

def get_transparency_location(image):
    '''获取基于透明元素裁切图片的左上角、右下角坐标

    :param image: cv2加载好的图像
    :return: (left, upper, right, lower)元组
    '''
    # 1. 扫描获得最左边透明点和最右边透明点坐标
    height, width, channel = image.shape  # 高、宽、通道数
    assert channel == 4  # 无透明通道报错
    first_location = None  # 最先遇到的透明点
    last_location = None  # 最后遇到的透明点
    first_transparency = []  # 从左往右最先遇到的透明点，元素个数小于等于图像高度
    last_transparency = []  # 从左往右最后遇到的透明点，元素个数小于等于图像高度
    for y, rows in enumerate(image):
        for x, BGRA in enumerate(rows):
            alpha = BGRA[3]
            if alpha != 0:
                if not first_location or first_location[1] != y:  # 透明点未赋值或为同一列
                    first_location = (x, y)  # 更新最先遇到的透明点
                    first_transparency.append(first_location)
                last_location = (x, y)  # 更新最后遇到的透明点
        if last_location:
            last_transparency.append(last_location)

    # 2. 矩形四个边的中点
    top = first_transparency[0]
    bottom = first_transparency[-1]
    left = None
    right = None
    for first, last in zip(first_transparency, last_transparency):
        if not left:
            left = first
        if not right:
            right = last
        if first[0] < left[0]:
            left = first
        if last[0] > right[0]:
            right = last

    # 3. 左上角、右下角
    upper_left = (left[0], top[1])  # 左上角
    bottom_right = (right[0], bottom[1])  # 右下角

    return upper_left[0], upper_left[1], bottom_right[0], bottom_right[1]

class DataFetcher:

    def __init__(self, username: str, password: str):
        if 'PYTHON_IN_DOCKER' not in os.environ:
            import dotenv
            dotenv.load_dotenv(verbose=True)
        self._username = username
        self._password = password
        self.onnx = ONNX("./captcha.onnx")

        self.DRIVER_IMPLICITY_WAIT_TIME = int(os.getenv("DRIVER_IMPLICITY_WAIT_TIME", 60))
        self.RETRY_TIMES_LIMIT = int(os.getenv("RETRY_TIMES_LIMIT", 5))
        self.LOGIN_EXPECTED_TIME = int(os.getenv("LOGIN_EXPECTED_TIME", 10))
        self.RETRY_WAIT_TIME_OFFSET_UNIT = int(os.getenv("RETRY_WAIT_TIME_OFFSET_UNIT", 10))
        self.IGNORE_USER_ID = os.getenv("IGNORE_USER_ID", "xxxxx,xxxxx").split(",")
        self.QR_CODE_LOGIN_WAIT_COUNT = int(os.getenv("QR_CODE_LOGIN_WAIT_COUNT", 7))
        self.QR_CODE_LOGIN_WAIT_TIME_INTERVAL_UNIT = int(os.getenv("QR_CODE_LOGIN_WAIT_TIME_INTERVAL_UNIT", 10))
        self.tou_price_resolver = TimeOfUsePriceResolver()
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
        trace_dir = DATA_DIR / "pages"
        trace_dir.mkdir(parents=True, exist_ok=True)
        return trace_dir

    def _session_file(self) -> Path:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return DATA_DIR / "sgcc_session.json"

    def _resolve_trace_label(self, label: Optional[str] = None) -> str:
        if label:
            return label
        frame = inspect.stack()[2]
        return f"{frame.function}_line_{frame.lineno}"

    def _log_page_state(self, driver, label: Optional[str] = None) -> None:
        if driver is None:
            return

        step_label = self._resolve_trace_label(label)
        safe_label = re.sub(r"[^a-zA-Z0-9_.-]+", "_", step_label)[:80]
        base_path = self._trace_dir() / safe_label

        try:
            current_url = driver.current_url
        except Exception as exc:
            current_url = f"<failed to read current_url: {exc}>"
        try:
            current_title = driver.title
        except Exception as exc:
            current_title = f"<failed to read title: {exc}>"
        try:
            page_source = driver.page_source or ""
        except Exception as exc:
            page_source = f"<failed to read page_source: {exc}>"

        logging.info("Page trace [%s] url=%s title=%s", step_label, current_url, current_title)

        try:
            (base_path.with_suffix(".html.txt")).write_text(
                f"step={step_label}\nurl={current_url}\ntitle={current_title}\n\n{page_source}",
                encoding="utf-8",
            )
        except Exception as exc:
            logging.warning("Failed to write HTML trace for [%s]: %s", step_label, exc)

        try:
            self._save_page_snapshot(driver, base_path.with_suffix(".png"))
        except Exception as exc:
            logging.warning("Failed to save screenshot for [%s]: %s", step_label, exc)

    def _clear_persisted_session(self) -> None:
        session_file = self._session_file()
        try:
            if session_file.exists():
                session_file.unlink()
                logging.info("Removed expired session file %s", session_file)
        except Exception as exc:
            logging.warning("Failed to remove session file %s: %s", session_file, exc)

    def _save_session(self, driver) -> None:
        session_file = self._session_file()
        try:
            payload = {
                "saved_at": datetime.now().isoformat(),
                "current_url": driver.current_url,
                "cookies": driver.get_cookies(),
            }
            session_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            logging.info("Saved login session to %s", session_file)
        except Exception as exc:
            logging.warning("Failed to persist login session: %s", exc)

    def _can_use_session(self, driver) -> bool:
        try:
            current_url = driver.current_url or ""
            if current_url.startswith(LOGIN_URL):
                return False
            markers = [
                (By.CLASS_NAME, "el-dropdown"),
                (By.XPATH, "//div[contains(@class,'el-tabs__nav')]"),
                (By.XPATH, "//span[contains(text(),'退出登录') or contains(text(),'我的')]"),
            ]
            for by, value in markers:
                if driver.find_elements(by, value):
                    return True
        except Exception:
            return False
        return False

    def _restore_session(self, driver) -> bool:
        session_file = self._session_file()
        if not session_file.exists():
            return False

        try:
            payload = json.loads(session_file.read_text(encoding="utf-8"))
            cookies = payload.get("cookies") or []
            if not cookies:
                logging.info("Session file %s has no cookies, skip restore.", session_file)
                return False

            driver.get("https://95598.cn/")
            for cookie in cookies:
                restored_cookie = dict(cookie)
                same_site = restored_cookie.get("sameSite")
                if same_site not in {"Strict", "Lax", "None"}:
                    restored_cookie.pop("sameSite", None)
                try:
                    driver.add_cookie(restored_cookie)
                except Exception as exc:
                    logging.debug("Skip one cookie during session restore: %s", exc)

            driver.get(BALANCE_URL)
            self._log_page_state(driver, "after_restore_session_open_balance")
            self._step_sleep(driver, "after_restore_session_open_balance")
            if self._can_use_session(driver):
                logging.info("Reused persisted login session successfully.")
                return True

            logging.info("Persisted session is no longer valid, will relogin.")
            self._clear_persisted_session()
            return False
        except Exception as exc:
            logging.warning("Failed to restore persisted session: %s", exc)
            self._clear_persisted_session()
            return False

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

    def _save_page_snapshot(self, driver, target_path: Path) -> None:
        """Default to fast viewport screenshots; full-page capture is opt-in for explicit debugging."""
        use_full_page = os.getenv("DEBUG_FULL_PAGE_SCREENSHOT", "false").lower() == "true"
        if use_full_page:
            try:
                metrics = driver.execute_cdp_cmd("Page.getLayoutMetrics", {})
                content_size = metrics.get("contentSize", {})
                width = max(1280, int(content_size.get("width", 1280)))
                height = max(720, int(content_size.get("height", 720)))
                driver.execute_cdp_cmd(
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "mobile": False,
                        "width": width,
                        "height": height,
                        "deviceScaleFactor": 1,
                    },
                )
                result = driver.execute_cdp_cmd(
                    "Page.captureScreenshot",
                    {
                        "format": "png",
                        "captureBeyondViewport": True,
                        "fromSurface": True,
                    },
                )
                target_path.write_bytes(base64.b64decode(result["data"]))
                logging.info("Saved full-page screenshot to %s", target_path)
                return
            except Exception as exc:
                logging.warning("Full-page screenshot failed, fallback to viewport screenshot: %s", exc)
            finally:
                try:
                    driver.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
                except Exception:
                    pass

        driver.save_screenshot(str(target_path))
        logging.info("Saved viewport screenshot to %s", target_path)

    def _step_sleep(self, driver, label: Optional[str] = None, multiplier: int = 1) -> None:
        step_label = self._resolve_trace_label(label)
        seconds = self.RETRY_WAIT_TIME_OFFSET_UNIT * multiplier
        logging.info("Sleep %ss for step [%s]", seconds, step_label)
        time.sleep(seconds)

    # @staticmethod
    def _click_button(self, driver, button_search_type, button_search_key):
        '''wrapped click function, click only when the element is clickable'''
        self._log_page_state(driver, f"before_click_{button_search_key}")
        click_element = driver.find_element(button_search_type, button_search_key)
        # logging.info(f"click_element:{button_search_key}.is_displayed() = {click_element.is_displayed()}\r")
        # logging.info(f"click_element:{button_search_key}.is_enabled() = {click_element.is_enabled()}\r")
        WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.element_to_be_clickable(click_element))
        driver.execute_script("arguments[0].click();", click_element)

    # @staticmethod
    def _is_captcha_legal(self, captcha):
        ''' check the ddddocr result, justify whether it's legal'''
        if (len(captcha) != 4):
            return False
        for s in captcha:
            if (not s.isalpha() and not s.isdigit()):
                return False
        return True

    def _sliding_track(self, driver, distance):
        """Human-like sliding: accelerate → cruise → decelerate → micro-rebound."""
        slider = driver.find_element(By.CLASS_NAME, "slide-verify-slider-mask-item")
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

    def _get_webdriver(self):
        if platform.system() == 'Windows':
            driver = webdriver.Edge(service=EdgeService(EdgeChromiumDriverManager(
            url="https://msedgedriver.microsoft.com/",
            latest_release_url="https://msedgedriver.microsoft.com/LATEST_RELEASE").install()))
        else:
            chrome_options = webdriver.ChromeOptions()
            chrome_options.add_argument("--headless=new")
            chrome_options.add_argument("--no-sandbox")
            chrome_options.add_argument("--disable-gpu")
            chrome_options.add_argument("--disable-dev-shm-usage")
            chrome_options.add_argument("--start-maximized")

            # --- 规避反爬 ---
            chrome_options.add_argument("--disable-blink-features=AutomationControlled")
            chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
            chrome_options.add_experimental_option("useAutomationExtension", False)
            chrome_options.add_argument(
                "user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
            chrome_options.set_capability("goog:loggingPrefs", {"performance": "ALL"})

            # 指定 chromium 和 chromedriver 的路径
            if 'PYTHON_IN_DOCKER' in os.environ:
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
            # sometimes ddddOCR may fail, so add retry logic)
            for retry_times in range(1, self.RETRY_TIMES_LIMIT + 1):

                el = driver.find_element(By.XPATH, '//*[@id="login_box"]/div[1]/div[1]/div[2]/span')
                driver.execute_script("arguments[0].click();", el)
                #get canvas image
                background_JS = 'return document.getElementById("slideVerify").childNodes[0].toDataURL("image/png");'
                # targe_JS = 'return document.getElementsByClassName("slide-verify-block")[0].toDataURL("image/png");'
                # get base64 image data
                im_info = driver.execute_script(background_JS)
                background = im_info.split(',')[1]
                background_image = base64_to_PLI(background)
                logging.info(f"Get electricity canvas image successfully.\r")
                distance = self.onnx.get_distance(background_image)
                # ONNX model detects on 416x416 space; scale to actual canvas width
                canvas_width = driver.execute_script(
                    'return document.getElementById("slideVerify").childNodes[0].width;'
                )
                scale = canvas_width / 416.0
                # https://github.com/ARC-MX/sgcc_electricity_new/issues/242
                img_distance = distance * scale # 图片空缺的实际距离

                # 滑块滑动和图片空缺的移动不一致
                max_sliding = 410 - 40 # 滑块最多可以滑动的距离  图片 - 滑块宽度 = 370
                img_max_sliding = 418 - 68 # 图片最多可以滑动的距离 滑动到最大时候会超出背景，且和滑块的相对位置会发生变化 最右侧是418 - 图片宽度 = 350
                sliding_scale = max_sliding / img_max_sliding # 滑块和图片滑动的比例 1.0571428571 图片滑动比较慢
                scaled_distance = round(img_distance * sliding_scale) # 滑块需要滑动的实际距离
                logging.info(f"CAPTCHA distance={distance}, img_distance={img_distance:.3f}, canvas_width={canvas_width}, scale={scale:.3f}, sliding_scale={sliding_scale:.3f}, scaled={scaled_distance}\r")

                self._sliding_track(driver, scaled_distance)
                self._step_sleep(driver, f"after_sliding_captcha_attempt_{retry_times}")
                if (driver.current_url == LOGIN_URL): # if login not success
                    try:
                        error = self._get_error_message(driver, "//div[@class='errmsg-tip']//span")
                        if error:
                            # 网络连接超时（RK001）,请重试！ 可能是登录次数过多导致
                            logging.info(f"Sliding CAPTCHA recognition failed [{error}] and reloaded.\r")
                        else:
                            logging.info(f"Sliding CAPTCHA recognition failed and reloaded.\r")

                        self._click_button(driver, By.CLASS_NAME, "el-button.el-button--primary")
                        self._step_sleep(driver, f"after_reload_login_attempt_{retry_times}")
                        continue
                    except:
                        logging.debug(
                            f"Login failed, maybe caused by invalid captcha, {self.RETRY_TIMES_LIMIT - retry_times} retry times left.")
                else:
                    return True
            logging.error(f"Login failed, maybe caused by Sliding CAPTCHA recognition failed")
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
                    return False

        logging.warning("qrcode Login timeout")

        return False

    def fetch(self):

        """main logic here"""

        driver = self._get_webdriver()
        ErrorWatcher.instance().set_driver(driver)

        driver.maximize_window()
        self._step_sleep(driver, "after_webdriver_init")
        logging.info("Webdriver initialized.")
        updator = SensorUpdator()

        try:
            if self._restore_session(driver):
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
                self._save_session(driver)
        except Exception as e:
            logging.error(
                f"Webdriver quit abnormly, reason: {e}. {self.RETRY_TIMES_LIMIT} retry times left.")
            driver.quit()
            return

        logging.info(f"Login successfully on {LOGIN_URL}")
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

                progress = updator.get_progress(user_id)
                should_open_balance_page = not (
                    self._is_progress_current(progress)
                    and self._has_completed_stage(progress, "balance")
                )

                if should_open_balance_page:
                    driver.get(BALANCE_URL)
                    self._log_page_state(driver, "after_open_balance_url")
                    self._step_sleep(driver, "after_open_balance_url")
                    self._choose_current_userid(driver, userid_index)
                    self._step_sleep(driver, f"after_choose_balance_user_{userid_index}")
                    current_userid = self._get_current_userid(driver)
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
                ) = self._get_all_data(driver, user_id, userid_index, updator)
                updator.update_one_userid(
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
        current_userid = driver.find_element(By.XPATH, '//*[@id="app"]/div/div/article/div/div/div[2]/div/div/div[1]/div[2]/div/div/div/div[2]/div/div[1]/div/ul/div/li[1]/span[2]').text
        return current_userid

    def _choose_current_userid(self, driver, userid_index):
        elements = driver.find_elements(By.CLASS_NAME, "button_confirm")
        if elements:
            self._click_button(driver, By.XPATH, f'''//*[@id="app"]/div/div[2]/div/div/div/div[2]/div[2]/div/button''')
        self._step_sleep(driver, f"after_user_confirm_dialog_{userid_index}")
        self._click_button(driver, By.CLASS_NAME, "el-input__suffix")
        self._step_sleep(driver, f"after_open_user_selector_{userid_index}")
        self._click_button(driver, By.XPATH, f"/html/body/div[2]/div[1]/div[1]/ul/li[{userid_index+1}]/span")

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
            return []
        if not self.db.connect_user_db(user_id):
            return []
        rows = []
        touched_years = set()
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

        return rows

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

    def _get_all_data(self, driver, user_id, userid_index, updator: SensorUpdator):
        progress = updator.get_progress(user_id)
        cached = updator.get_cached_user_data(user_id)
        if not self._is_progress_current(progress):
            updator.update_progress_stage(user_id, "none", fetch_date=self._progress_date())
            progress = updator.get_progress(user_id)
            cached = updator.get_cached_user_data(user_id)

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
                updator.save_partial_data(user_id, balance=balance)
                updator.update_progress_stage(user_id, "balance", fetch_date=self._progress_date())
                progress = updator.get_progress(user_id)
        #time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
        # swithc to electricity usage page
        driver.get(ELECTRIC_USAGE_URL)
        self._log_page_state(driver, f"after_open_usage_url_for_{user_id}")
        self._step_sleep(driver, f"after_open_usage_url_for_{user_id}")
        self._choose_current_userid(driver, userid_index)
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
            updator.save_partial_data(user_id, yearly_usage=yearly_usage, yearly_charge=yearly_charge)
            updator.update_progress_stage(user_id, "yearly", fetch_date=self._progress_date())
            progress = updator.get_progress(user_id)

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
                updator.save_partial_data(
                    user_id,
                    month_usage=month_usage[-1] if month_usage else None,
                    month_charge=month_charge[-1] if month_charge else None,
                )
                updator.update_progress_stage(user_id, "monthly", fetch_date=self._progress_date())
                progress = updator.get_progress(user_id)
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
                updator.save_partial_data(
                    user_id,
                    last_daily_date=last_daily_date,
                    last_daily_usage=last_daily_usage,
                )
                updator.update_progress_stage(user_id, "daily", fetch_date=self._progress_date())
                progress = updator.get_progress(user_id)
        valley_usage = cached.get("valley_usage")
        flat_usage = cached.get("flat_usage")
        peak_usage = cached.get("peak_usage")
        tip_usage = cached.get("tip_usage")
        if self._has_completed_stage(progress, "tou"):
            logging.info("Skip TOU fetch for %s because today's progress already exists.", user_id)
        else:
            valley_usage, flat_usage, peak_usage, tip_usage = self._get_latest_daily_usage_breakdown(driver)
            if any(value is not None for value in (valley_usage, flat_usage, peak_usage, tip_usage)):
                logging.info(
                    f"Get latest time-of-use power usage for {user_id} successfully, valley={valley_usage} KWh, flat={flat_usage} KWh, peak={peak_usage} KWh, tip={tip_usage} KWh."
                )
                updator.save_partial_data(
                    user_id,
                    valley_usage=valley_usage,
                    flat_usage=flat_usage,
                    peak_usage=peak_usage,
                    tip_usage=tip_usage,
                )
                updator.update_progress_stage(user_id, "tou", fetch_date=self._progress_date())
                progress = updator.get_progress(user_id)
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
            )
            updator.save_partial_data(user_id, last_daily_charge=last_daily_charge)
            updator.update_progress_stage(user_id, "persist", fetch_date=self._progress_date())
            progress = updator.get_progress(user_id)
        else:
            logging.info("db is None, we will not store the data to the database.")

        if self.db is not None:
            if self._has_completed_stage(progress, "billing"):
                logging.info("Skip monthly billing TOU fetch for %s because today's progress already exists.", user_id)
            else:
                bill_rows = self._sync_monthly_bill_tou(driver, user_id)
                if bill_rows:
                    months = ", ".join(row["month"] for row in bill_rows)
                    logging.info("Synced monthly bill TOU for %s: %s", user_id, months)
                    updator.update_progress_stage(user_id, "billing", fetch_date=self._progress_date())
                    progress = updator.get_progress(user_id)
                else:
                    logging.warning("No monthly bill TOU data was synced for %s", user_id)

        if self.db is None or self._has_completed_stage(progress, "billing"):
            updator.update_progress_stage(user_id, "complete", fetch_date=self._progress_date())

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
            # 刷新网页
            driver.refresh()
            self._step_sleep(driver, "after_refresh_user_list_page")
            element = WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.presence_of_element_located((By.CLASS_NAME, 'el-dropdown')))
            # click roll down button for user id
            self._click_button(driver, By.XPATH, "//div[@class='el-dropdown']/span")
            logging.debug(f'''self._click_button(driver, By.XPATH, "//div[@class='el-dropdown']/span")''')
            self._step_sleep(driver, "after_open_user_dropdown")
            # wait for roll down menu displayed
            target = driver.find_element(By.CLASS_NAME, "el-dropdown-menu.el-popper").find_element(By.TAG_NAME, "li")
            logging.debug(f'''target = driver.find_element(By.CLASS_NAME, "el-dropdown-menu.el-popper").find_element(By.TAG_NAME, "li")''')
            self._step_sleep(driver, "after_find_user_dropdown_target")
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.visibility_of(target))
            self._step_sleep(driver, "after_user_dropdown_visible")
            logging.debug(f'''WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(EC.visibility_of(target))''')
            WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME).until(
                EC.text_to_be_present_in_element((By.XPATH, "//ul[@class='el-dropdown-menu el-popper']/li"), ":"))
            self._step_sleep(driver, "after_user_dropdown_text_ready")

            # get user id one by one
            userid_elements = driver.find_element(By.CLASS_NAME, "el-dropdown-menu.el-popper").find_elements(By.TAG_NAME, "li")
            userid_list = []
            for element in userid_elements:
                userid_list.append(re.findall("[0-9]+", element.text)[-1])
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
    ):
        if not self.db.connect_user_db(user_id):
            logging.info("The database creation failed and the data was not written correctly.")
            return last_daily_charge

        if date:
            for index in range(len(date)):
                existing_tou = self.db.get_daily_tou_values(date[index])
                payload = {
                    'date': date[index],
                    'total_usage': float(usages[index]),
                    'total_charge': None,
                    'valley_usage': existing_tou.get('valley_usage', 0.0),
                    'flat_usage': existing_tou.get('flat_usage', 0.0),
                    'peak_usage': existing_tou.get('peak_usage', 0.0),
                    'tip_usage': existing_tou.get('tip_usage', 0.0),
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
