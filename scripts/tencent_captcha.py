import json
import logging
import random
import re
import time
from io import BytesIO

from PIL import Image
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.wait import WebDriverWait
from captcha_solver import PointClickImageSolver, capture_element_image


class TencentCaptchaHandler:
    """Tencent captcha DOM detection, diagnostics, and local point-click solving."""

    capture_element_image = staticmethod(capture_element_image)

    def __init__(self, trace_dir, log_page_state, step_sleep, confirm_login_success):
        self._trace_dir = trace_dir
        self._log_page_state = log_page_state
        self._step_sleep = step_sleep
        self._confirm_login_success = confirm_login_success
        self._point_click_solver = PointClickImageSolver()

    def has_captcha(self, driver) -> bool:
        try:
            return self._get_visible_widget(driver) is not None
        except Exception:
            return False

    @staticmethod
    def _get_visible_widget(driver):
        try:
            return driver.execute_script(
                """
                const selectors = [
                  '.tencent-captcha-dy__warp',
                  '.tencent-captcha-dy__wrapper',
                  '.tencent-captcha__wrapper',
                  '[class*="tencent-captcha-dy__content"]'
                ];
                const nodes = selectors.flatMap((selector) => Array.from(document.querySelectorAll(selector)));
                return nodes.find((el) => {
                  const rect = el.getBoundingClientRect();
                  const style = window.getComputedStyle(el);
                  const inViewport = rect.bottom > 0 && rect.right > 0
                    && rect.top < window.innerHeight && rect.left < window.innerWidth;
                  return rect.width > 40 && rect.height > 40
                    && style.display !== 'none'
                    && style.visibility !== 'hidden'
                    && inViewport;
                }) || null;
                """
            )
        except Exception:
            return None

    def get_visible_descendant(self, driver, selectors, min_width: int = 20, min_height: int = 20):
        try:
            widget = self._get_visible_widget(driver)
            if not widget:
                return None
            return driver.execute_script(
                """
                const root = arguments[0];
                const selectors = arguments[1];
                const minWidth = arguments[2];
                const minHeight = arguments[3];
                const nodes = selectors.flatMap((selector) => Array.from(root.querySelectorAll(selector)));
                return nodes
                  .filter((el) => {
                    const rect = el.getBoundingClientRect();
                    const style = window.getComputedStyle(el);
                    const inViewport = rect.bottom > 0 && rect.right > 0
                      && rect.top < window.innerHeight && rect.left < window.innerWidth;
                    return rect.width >= minWidth
                      && rect.height >= minHeight
                      && style.display !== 'none'
                      && style.visibility !== 'hidden'
                      && inViewport;
                  })
                  .sort((a, b) => {
                    const ar = a.getBoundingClientRect();
                    const br = b.getBoundingClientRect();
                    return (br.width * br.height) - (ar.width * ar.height);
                  })[0] || null;
                """,
                widget,
                selectors,
                min_width,
                min_height,
            )
        except Exception:
            return None

    def get_info(self, driver):
        try:
            return driver.execute_script(
                """
                const textOf = (selector) => {
                  const el = document.querySelector(selector);
                  return el ? (el.innerText || el.textContent || '').trim() : '';
                };
                const exists = (selector) => !!document.querySelector(selector);
                const prompt =
                  textOf('.tencent-captcha-dy__header-text') ||
                  textOf('.tencent-captcha-dy__question') ||
                  textOf('.tencent-captcha-dy__title') ||
                  textOf('.tencent-captcha__title') ||
                  textOf('.tencent-captcha-dy__sub-title') ||
                  textOf('.tencent-captcha__sub-title') ||
                  textOf('.tencent-captcha-dy__network-status-text') ||
                  '';
                const hasSlider =
                  exists('.tencent-captcha-dy__verify-slider-area') ||
                  exists('.tencent-captcha-dy__slider-groove') ||
                  exists('.tencent-captcha-dy__slider-block');
                const hasPointClick =
                  /依次点击|顺序点击|点击下图|文字点选|请点击/i.test(prompt) ||
                  exists('.tencent-captcha-dy__click-type-wrap') ||
                  exists('.tencent-captcha-dy__click-word') ||
                  exists('.tencent-captcha-dy__point-area') ||
                  exists('.tencent-captcha-dy__word-content');
                const sliderPrompt = /拖动|拼图|滑块/i.test(prompt);

                let mode = 'unknown';
                if (sliderPrompt || (hasSlider && !hasPointClick)) {
                  mode = 'slider';
                } else if (hasPointClick) {
                  mode = 'point_click';
                } else if (hasSlider) {
                  mode = 'slider';
                }
                return {
                  mode,
                  prompt,
                  has_mask: exists('.tencent-captcha-dy__mask, .tencent-captcha__mask-layer'),
                  has_slider: hasSlider,
                  has_point_area: exists('.tencent-captcha-dy__point-area, .tencent-captcha-dy__click-word'),
                  has_click_type_wrap: exists('.tencent-captcha-dy__click-type-wrap'),
                };
                """
            ) or {"mode": "unknown", "prompt": ""}
        except Exception as exc:
            return {"mode": "unknown", "prompt": "", "error": str(exc)}

    def get_presence_snapshot(self, driver):
        try:
            return driver.execute_script(
                """
                const selectors = [
                  '.tencent-captcha-dy__warp',
                  '.tencent-captcha-dy__wrapper',
                  '.tencent-captcha__wrapper',
                  '.tencent-captcha-dy__body-wrap',
                  '.tencent-captcha-dy__image-area',
                  '.tencent-captcha-dy__verify-bg',
                  '.tencent-captcha-dy__verify-bg-img',
                  '.tencent-captcha-dy__slider-block'
                ];
                return selectors.map((selector) => {
                  const elements = Array.from(document.querySelectorAll(selector));
                  return {
                    selector,
                    count: elements.length,
                    items: elements.slice(0, 3).map((el) => {
                      const rect = el.getBoundingClientRect();
                      const style = window.getComputedStyle(el);
                      return {
                        className: el.className || '',
                        text: (el.innerText || el.textContent || '').trim().slice(0, 80),
                        width: rect.width,
                        height: rect.height,
                        top: rect.top,
                        left: rect.left,
                        display: style.display,
                        visibility: style.visibility,
                        opacity: style.opacity,
                      };
                    }),
                  };
                });
                """
            )
        except Exception as exc:
            return {"error": str(exc)}

    def capture_state(self, driver, label: str) -> None:
        self._log_page_state(driver, label)
        trace_dir = self._trace_dir()
        safe_label = re.sub(r"[^a-zA-Z0-9_.-]+", "_", label)[:80]
        info_path = trace_dir / f"{safe_label}.captcha.txt"
        shot_path = trace_dir / f"{safe_label}.captcha.png"
        info = self.get_info(driver)
        try:
            info_path.write_text(
                json.dumps(info, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logging.warning("Failed to write Tencent captcha info for [%s]: %s", label, exc)
        try:
            widget = self._get_visible_widget(driver)
            if not widget:
                logging.info("Tencent captcha widget element not found for screenshot [%s].", label)
                return
            shot_path.write_bytes(self.capture_element_image(driver, widget))
            logging.info("Saved Tencent captcha widget screenshot to %s", shot_path)
        except Exception as exc:
            logging.warning("Failed to save Tencent captcha widget screenshot for [%s]: %s", label, exc)

    def clear_overlay(self, driver) -> None:
        try:
            driver.execute_script(
                """
                const selectors = [
                  '.tencent-captcha-dy__mask',
                  '.tencent-captcha-dy__wrapper',
                  '.tencent-captcha__mask-layer',
                  '[class*="tencent-captcha-dy__mask"]',
                  '[class*="tencent-captcha-dy__wrapper"]'
                ];
                selectors.forEach((selector) => {
                  document.querySelectorAll(selector).forEach((element) => {
                    element.style.display = 'none';
                    element.style.visibility = 'hidden';
                    element.style.pointerEvents = 'none';
                  });
                });
                """
            )
        except Exception:
            pass

    def solve_point_click_captcha(self, driver) -> bool:
        trace_dir = self._trace_dir()
        answer_image = None
        bg_image = None
        try:
            info = self.get_info(driver)
            if info.get("mode") != "point_click":
                return False

            widget_element = WebDriverWait(driver, 5).until(
                lambda _driver: self._get_visible_widget(_driver)
            )
            answer_element = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, ".tencent-captcha-dy__header-answer img"))
            )
            bg_element = WebDriverWait(driver, 5).until(
                lambda _driver: self.get_visible_descendant(
                    _driver,
                    [
                        ".tencent-captcha-dy__point-area",
                        ".tencent-captcha-dy__click-type-wrap",
                        ".tencent-captcha-dy__verify-bg-img",
                        ".tencent-captcha-dy__verify-bg",
                        ".tencent-captcha-dy__image-area",
                    ],
                    min_width=80,
                    min_height=80,
                )
            )
            widget_image = Image.open(BytesIO(self.capture_element_image(driver, widget_element))).convert("RGB")
            bg_image = Image.open(BytesIO(self.capture_element_image(driver, bg_element))).convert("RGB")
            widget_rect = widget_element.rect
            bg_rect = bg_element.rect
            widget_scale_x = widget_image.width / widget_rect["width"]
            widget_scale_y = widget_image.height / widget_rect["height"]
            candidate_box = (
                int(round((bg_rect["x"] - widget_rect["x"]) * widget_scale_x)),
                int(round((bg_rect["y"] - widget_rect["y"]) * widget_scale_y)),
                int(round((bg_rect["x"] - widget_rect["x"] + bg_rect["width"]) * widget_scale_x)),
                int(round((bg_rect["y"] - widget_rect["y"] + bg_rect["height"]) * widget_scale_y)),
            )
            ocr_points = self._point_click_solver.solve_widget_ocr(widget_image, candidate_box)
            if ocr_points:
                bg_scale_x = bg_rect["width"] / bg_image.width
                bg_scale_y = bg_rect["height"] / bg_image.height
                for x, y in ocr_points:
                    x_offset = int((x * bg_scale_x) - (bg_rect["width"] / 2))
                    y_offset = int((y * bg_scale_y) - (bg_rect["height"] / 2))
                    ActionChains(driver).move_to_element_with_offset(
                        bg_element, x_offset, y_offset
                    ).pause(random.uniform(0.05, 0.15)).click().perform()
                    time.sleep(random.uniform(0.25, 0.55))
                confirm = WebDriverWait(driver, 5).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, ".tencent-captcha-dy__verify-confirm-btn"))
                )
                WebDriverWait(driver, 5).until(
                    lambda _driver: "disabled" not in (confirm.get_attribute("class") or "")
                )
                driver.execute_script("arguments[0].click();", confirm)
                self._step_sleep(driver, "after_tencent_point_click_submit")
                success = self._confirm_login_success(driver) or not self.has_captcha(driver)
                if success:
                    return True

            answer_image = self._point_click_solver.trim_nonwhite_border(
                Image.open(BytesIO(self.capture_element_image(driver, answer_element))).convert("RGB"),
                threshold=245,
                padding=4,
            )
            bg_image = Image.open(BytesIO(self.capture_element_image(driver, bg_element))).convert("RGB")
            solutions = self._point_click_solver.ranked_solutions_from_images(answer_image, bg_image, limit=3)
            if not solutions:
                answer_path = trace_dir / "tencent_point_click_answer_failed.png"
                bg_path = trace_dir / "tencent_point_click_bg_failed.png"
                answer_image.save(answer_path)
                bg_image.save(bg_path)
                logging.info("Saved Tencent point-click failure assets to %s and %s", answer_path, bg_path)
                return False

            bg_rect = bg_element.rect
            x_scale = bg_rect["width"] / bg_image.width
            y_scale = bg_rect["height"] / bg_image.height
            for solution_index, (average_score, points) in enumerate(solutions, start=1):
                logging.info(
                    "Trying point-click image solution #%s: points=%s average_score=%.3f",
                    solution_index,
                    [(round(x, 1), round(y, 1), round(score, 3)) for x, y, score in points],
                    average_score,
                )
                for x, y, _score in points:
                    x_offset = int((x * x_scale) - (bg_rect["width"] / 2))
                    y_offset = int((y * y_scale) - (bg_rect["height"] / 2))
                    ActionChains(driver).move_to_element_with_offset(
                        bg_element, x_offset, y_offset
                    ).pause(random.uniform(0.05, 0.15)).click().perform()
                    time.sleep(random.uniform(0.25, 0.55))

                confirm = WebDriverWait(driver, 5).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, ".tencent-captcha-dy__verify-confirm-btn"))
                )
                WebDriverWait(driver, 5).until(
                    lambda _driver: "disabled" not in (confirm.get_attribute("class") or "")
                )
                driver.execute_script("arguments[0].click();", confirm)
                self._step_sleep(driver, "after_tencent_point_click_submit")
                success = self._confirm_login_success(driver) or not self.has_captcha(driver)
                if success:
                    return True
                if solution_index < len(solutions) and self.has_captcha(driver):
                    logging.info("Point-click image solution #%s failed, retrying next ranked solution.", solution_index)
                    self.capture_state(driver, f"tencent_point_click_retry_{solution_index}")
                    answer_element = WebDriverWait(driver, 5).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, ".tencent-captcha-dy__header-answer img"))
                    )
                    bg_element = WebDriverWait(driver, 5).until(
                        lambda _driver: self.get_visible_descendant(
                            _driver,
                            [
                                ".tencent-captcha-dy__point-area",
                                ".tencent-captcha-dy__click-type-wrap",
                                ".tencent-captcha-dy__verify-bg-img",
                                ".tencent-captcha-dy__verify-bg",
                                ".tencent-captcha-dy__image-area",
                            ],
                            min_width=80,
                            min_height=80,
                        )
                    )
                    answer_image = self._point_click_solver.trim_nonwhite_border(
                        Image.open(BytesIO(self.capture_element_image(driver, answer_element))).convert("RGB"),
                        threshold=245,
                        padding=4,
                    )
                    bg_image = Image.open(BytesIO(self.capture_element_image(driver, bg_element))).convert("RGB")
                    bg_rect = bg_element.rect
                    x_scale = bg_rect["width"] / bg_image.width
                    y_scale = bg_rect["height"] / bg_image.height
                    continue

                answer_path = trace_dir / "tencent_point_click_answer_failed.png"
                bg_path = trace_dir / "tencent_point_click_bg_failed.png"
                answer_image.save(answer_path)
                bg_image.save(bg_path)
                logging.info("Saved Tencent point-click post-click failure assets to %s and %s", answer_path, bg_path)
                return False
            return False
        except Exception as exc:
            logging.warning("Tencent point-click captcha solver failed: %s", exc)
            if answer_image is not None and bg_image is not None:
                try:
                    answer_path = trace_dir / "tencent_point_click_answer_failed.png"
                    bg_path = trace_dir / "tencent_point_click_bg_failed.png"
                    answer_image.save(answer_path)
                    bg_image.save(bg_path)
                    logging.info("Saved Tencent point-click exception assets to %s and %s", answer_path, bg_path)
                except Exception:
                    pass
            self.capture_state(driver, "tencent_point_click_solver_failed")
            return False
