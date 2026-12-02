from __future__ import annotations

import ctypes
import json
import os
import time
from ctypes import wintypes

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import cv2
import numpy as np
from PIL import ImageGrab
from pywinauto import Desktop
from rapidocr_onnxruntime import RapidOCR

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def process_path(pid: int) -> str:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(handle)
    return ""


def find_course_window():
    user32 = ctypes.windll.user32
    candidates = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if not cls.value.startswith("Chrome_WidgetWin"):
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width < 600 or height < 600:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        path = process_path(pid.value)
        if "WeChatAppEx.exe" not in path and "Weixin.exe" not in path:
            return True
        candidates.append((width * height, hwnd))
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    if not candidates:
        raise RuntimeError("WeChat course window not found")
    candidates.sort(reverse=True)
    return candidates[0][1]


class CourseBot:
    def __init__(self, hwnd=None, output_dir="work/screens/bot"):
        self.hwnd = hwnd or find_course_window()
        self.app = Desktop(backend="uia").window(handle=self.hwnd)
        self.app.maximize()
        self.app.set_focus()
        time.sleep(0.8)
        self.ocr = RapidOCR()
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs("work/logs", exist_ok=True)
        self.log_path = os.path.join("work/logs", "bot.jsonl")
        self.log_file = open(self.log_path, "a", encoding="utf-8")
        self.started = time.time()
        self.lesson_texts = []

    def log(self, event, **data):
        row = {"t": round(time.time() - self.started, 3), "event": event, **data}
        self.log_file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.log_file.flush()

    def close(self):
        self.log_file.close()

    def rect(self):
        return self.app.rectangle()

    def grab(self):
        r = self.rect()
        im = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True)
        return im, r

    def click_screen(self, x, y):
        user32 = ctypes.windll.user32
        foreground = user32.GetForegroundWindow()
        foreground_thread = user32.GetWindowThreadProcessId(foreground, None)
        target_thread = user32.GetWindowThreadProcessId(self.hwnd, None)
        attached = False
        if foreground_thread and target_thread and foreground_thread != target_thread:
            attached = bool(user32.AttachThreadInput(foreground_thread, target_thread, True))
        try:
            user32.BringWindowToTop(self.hwnd)
            user32.SetForegroundWindow(self.hwnd)
            user32.SetFocus(self.hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(foreground_thread, target_thread, False)
        time.sleep(0.12)
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.08)
        user32.mouse_event(0x0004, 0, 0, 0, 0)

    def hyperlink(self, fragment):
        for element in self.app.descendants():
            try:
                info = element.element_info
                if info.control_type == "Hyperlink" and fragment in (info.class_name or ""):
                    return element
            except Exception:
                pass
        return None

    def invoke_hyperlink(self, fragment):
        element = self.hyperlink(fragment)
        if element is None:
            return False
        try:
            element.invoke()
            return True
        except Exception as exc:
            self.log("invoke_error", fragment=fragment, error=repr(exc))
            return False

    def find_next(self, im):
        arr = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
        h, w = arr.shape[:2]
        hsv = cv2.cvtColor(arr, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array([18, 120, 180]), np.array([40, 255, 255]))
        mask[: int(h * 0.75), :] = 0
        mask[:, : int(w * 0.25)] = 0
        mask[:, int(w * 0.75) :] = 0
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        candidates = []
        for index in range(1, count):
            x, y, bw, bh, area = [int(value) for value in stats[index]]
            if 120 <= bw <= 230 and 30 <= bh <= 90 and area > 3000:
                candidates.append((x + bw // 2, y + bh // 2, bw, bh))
        return sorted(candidates, key=lambda item: item[0])[-1] if candidates else None

    def find_next_text(self, im):
        w, h = im.size
        crop_box = (int(w * 0.25), int(h * 0.72), int(w * 0.75), h)
        crop = im.crop(crop_box)
        result, _ = self.ocr(crop)
        if not result:
            return None
        for line in result:
            points, text, score = line
            if "下一页" in text or "下一頁" in text:
                xs = [point[0] for point in points]
                ys = [point[1] for point in points]
                return (
                    int(crop_box[0] + (min(xs) + max(xs)) / 2),
                    int(crop_box[1] + (min(ys) + max(ys)) / 2),
                    text,
                )
        return None

    def find_play(self, im):
        arr = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        x0, y0 = int(w * 0.30), int(h * 0.08)
        roi = gray[y0 : int(h * 0.88), x0 : int(w * 0.70)]
        roi = cv2.medianBlur(roi, 5)
        circles = cv2.HoughCircles(
            roi,
            cv2.HOUGH_GRADIENT,
            dp=1.2,
            minDist=80,
            param1=80,
            param2=30,
            minRadius=25,
            maxRadius=55,
        )
        if circles is None:
            return None
        for circle in circles[0]:
            cx, cy, radius = [int(value) for value in circle]
            gx, gy = x0 + cx, y0 + cy
            if not (1150 <= gx <= 1430 and 350 <= gy <= 1150):
                continue
            patch = gray[max(0, gy - 18) : gy + 18, max(0, gx - 12) : gx + 28]
            if patch.size == 0:
                continue
            bright = int((patch > 190).sum())
            mean = float(patch.mean())
            if 80 <= bright <= 500 and 70 <= mean <= 180:
                return gx, gy, radius, bright, mean
        return None

    def ocr_content(self, im):
        w, h = im.size
        crop_box = (int(w * 0.30), int(h * 0.05), int(w * 0.70), int(h * 0.86))
        crop = im.crop(crop_box)
        result, _ = self.ocr(crop)
        items = []
        if result:
            for line in result:
                points, text, score = line
                xs = [point[0] for point in points]
                ys = [point[1] for point in points]
                items.append(
                    {
                        "text": text,
                        "score": float(score),
                        "rect": [
                            int(crop_box[0] + min(xs)),
                            int(crop_box[1] + min(ys)),
                            int(crop_box[0] + max(xs)),
                            int(crop_box[1] + max(ys)),
                        ],
                    }
                )
        return items

    def start_if_needed(self):
        if self.hyperlink("btn-start") is None:
            return False
        if not self.invoke_hyperlink("btn-start"):
            return False
        self.log("start_clicked")
        time.sleep(2.2)
        im, r = self.grab()
        play = self.find_play(im)
        if play:
            gx, gy, radius, bright, mean = play
            self.log("play_found", x=int(r.left + gx), y=int(r.top + gy), radius=radius, bright=bright, mean=mean)
            self.click_screen(r.left + gx, r.top + gy)
            time.sleep(1.2)
        return True

    def run_until_test(self, max_seconds=600, max_next_clicks=80, stop_on_test=True):
        self.start_if_needed()
        last_next_click = 0.0
        no_next_since = time.time()
        last_ocr = 0.0
        last_bottom_ocr = 0.0
        next_clicks = 0
        ocr_count = 0

        while time.time() - self.started < max_seconds and next_clicks < max_next_clicks:
            im, r = self.grab()
            if self.hyperlink("btn-ce") is not None:
                path = os.path.join(self.output_dir, "test_page.png")
                im.save(path)
                self.log("test_detected", path=path, next_clicks=next_clicks)
                return "test"

            button = self.find_next(im)
            if button:
                no_next_since = time.time()
                if time.time() - last_next_click > 2.0:
                    gx, gy, bw, bh = button
                    path = os.path.join(self.output_dir, f"page_{next_clicks + 1:03d}_next.png")
                    im.save(path)
                    if self.invoke_hyperlink("btn-next"):
                        next_clicks += 1
                        last_next_click = time.time()
                        self.log(
                            "next_clicked",
                            page=next_clicks,
                            center=[int(r.left + gx), int(r.top + gy)],
                            box=[bw, bh],
                            screenshot=path,
                        )
                        time.sleep(1.2)
                        continue
            else:
                if time.time() - last_bottom_ocr > 1.2 and time.time() - last_next_click > 2.0:
                    last_bottom_ocr = time.time()
                    text_button = self.find_next_text(im)
                    if text_button is not None:
                        gx, gy, button_text = text_button
                        path = os.path.join(self.output_dir, f"page_{next_clicks + 1:03d}_next_text.png")
                        im.save(path)
                        self.click_screen(r.left + gx, r.top + gy)
                        next_clicks += 1
                        last_next_click = time.time()
                        no_next_since = time.time()
                        self.log(
                            "next_text_clicked",
                            page=next_clicks,
                            text=button_text,
                            center=[int(r.left + gx), int(r.top + gy)],
                            screenshot=path,
                        )
                        time.sleep(1.2)
                        continue
                if time.time() - last_next_click > 2.0 and time.time() - no_next_since > 8.0 and time.time() - last_ocr > 2.5:
                    last_ocr = time.time()
                    ocr_count += 1
                    items = self.ocr_content(im)
                    self.lesson_texts.extend(item['text'] for item in items)
                    texts = [item["text"] for item in items]
                    joined = " | ".join(texts)
                    self.log("ocr", n=ocr_count, texts=texts)
                    if stop_on_test and ("开始测试" in joined or "完成本课程学习" in joined):
                        path = os.path.join(self.output_dir, "lesson_complete.png")
                        im.save(path)
                        self.log("lesson_complete_detected", path=path)
                        return "complete"
                    if any(keyword in joined for keyword in ["安全验证", "拖动下方拼图", "验证码", "拖动滑块"]):
                        path = os.path.join(self.output_dir, "captcha_stop.png")
                        im.save(path)
                        self.log("captcha_detected", path=path)
                        return "captcha"
                    hit = next(
                        (
                            item
                            for item in items
                            if any(keyword in item["text"] for keyword in ["点击即可查看", "点击查看", "点击请看", "点击翻看", "点击展开", "点击了解", "点击翻牌", "点击翻开", "点击卡片", "点击打开", "点我", "轻触", "翻开", "翻牌"])
                        ),
                        None,
                    )
                    if hit and time.time() - last_next_click > 4.0:
                        rect = hit["rect"]
                        gx = (rect[0] + rect[2]) // 2
                        gy = (rect[1] + rect[3]) // 2
                        self.log("interaction_click", hit=hit, click=[int(r.left + gx), int(r.top + gy)])
                        self.click_screen(r.left + gx, r.top + gy)
                        time.sleep(1.0)
                        path = os.path.join(self.output_dir, f"interaction_{ocr_count:03d}.png")
                        im2, _ = self.grab()
                        im2.save(path)
                        continue
                if time.time() - no_next_since > 75.0:
                    path = os.path.join(self.output_dir, "stuck.png")
                    im.save(path)
                    self.log("stuck", path=path, next_clicks=next_clicks)
                    return "stuck"
            time.sleep(0.7)

        self.log("loop_limit", next_clicks=next_clicks)
        return "limit"


def main():
    bot = CourseBot()
    try:
        result = bot.run_until_test()
        print(result)
    finally:
        bot.close()


if __name__ == "__main__":
    main()
