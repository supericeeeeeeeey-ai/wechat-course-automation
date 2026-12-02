from __future__ import annotations

import ctypes
import json
import os
import time

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from course_bot import CourseBot


ACTION_RULES = (
    ("点击继续", 100),
    ("下一关", 95),
    ("开始游戏", 90),
    ("开始测试", 90),
    ("突然想起昨天看的视频", 85),
    ("点击返回", 85),
    ("继续", 80),
    ("怎么用", 78),
    ("我知道了", 75),
    ("下一步", 70),
    ("跳过", 68),
    ("完成学习", 65),
    ("返回列表", 60),
    ("点击去劝劝另一个室友", 50),
)

DANGER_WORDS = (
    "电梯",
    "电脑",
    "贵重",
    "财物",
    "返回",
    "回去",
    "朝着光",
    "光走",
    "跳楼",
    "窗户",
    "躲进",
    "卫生间",
    "原地",
    "收拾",
    "拍照",
    "看热闹",
    "贪恋",
)

SAFE_WORDS = (
    "不要",
    "不能",
    "别",
    "低姿",
    "湿毛巾",
    "捂住",
    "关门",
    "楼梯",
    "安全出口",
    "疏散",
    "报警",
    "119",
    "呼救",
    "趴下",
    "爬行",
    "远离",
    "空旷",
    "听从",
    "指示",
)


def focus_window(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    foreground = user32.GetForegroundWindow()
    foreground_thread = user32.GetWindowThreadProcessId(foreground, None)
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    attached = False
    if foreground_thread and target_thread and foreground_thread != target_thread:
        attached = bool(user32.AttachThreadInput(foreground_thread, target_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(foreground_thread, target_thread, False)


class FireGameBot(CourseBot):
    def __init__(self, output_dir="work/screens/fire_game"):
        super().__init__(output_dir=output_dir)
        self.ocr = RapidOCR()
        self.log_path = os.path.join("work/logs", "fire_game.jsonl")
        self.log_handle = open(self.log_path, "a", encoding="utf-8")
        self.last_signature = ""
        self.last_click_at = 0.0
        self.last_click_text = ""
        self.pending_after_click = None

    def game_log(self, event: str, **data) -> None:
        row = {"time": time.strftime("%H:%M:%S"), "event": event, **data}
        self.log_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.log_handle.flush()
        print(json.dumps(row, ensure_ascii=False), flush=True)

    def close(self) -> None:
        self.log_handle.close()
        super().close()

    def content_crop(self, image):
        width, height = image.size
        left = max(0, (width - 870) // 2)
        right = min(width, left + 870)
        return image.crop((left, 70, right, height - 5)), left, 70

    def read_screen(self):
        focus_window(self.hwnd)
        time.sleep(0.35)
        image, rect = self.grab()
        crop, crop_left, crop_top = self.content_crop(image)
        result, _ = self.ocr(np.array(crop))
        items = []
        for box, text, score in result or []:
            if float(score) < 0.45:
                continue
            xs = [int(point[0]) for point in box]
            ys = [int(point[1]) for point in box]
            items.append(
                {
                    "text": text.strip(),
                    "score": round(float(score), 3),
                    "center": [crop_left + (min(xs) + max(xs)) // 2, crop_top + (min(ys) + max(ys)) // 2],
                    "box": [crop_left + min(xs), crop_top + min(ys), crop_left + max(xs), crop_top + max(ys)],
                }
            )
        items.sort(key=lambda item: (item["center"][1], item["center"][0]))
        return items, rect

    def click_item(self, item: dict, rect) -> None:
        x = rect.left + item["center"][0]
        y = rect.top + item["center"][1]
        focus_window(self.hwnd)
        time.sleep(0.2)
        self.click_screen(x, y)
        self.last_click_at = time.time()
        self.last_click_text = item["text"]
        self.game_log("click", text=item["text"], x=int(x), y=int(y))

    def find_action(self, items):
        candidates = []
        for item in items:
            for keyword, priority in ACTION_RULES:
                if keyword in item["text"]:
                    candidates.append((priority, item))
        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return candidates[0][1]

    def option_for_button(self, button: dict, items):
        candidates = []
        for item in items:
            if item is button or "劝劝他" in item["text"]:
                continue
            horizontal = abs(item["center"][0] - button["center"][0])
            vertical_gap = button["center"][1] - item["box"][3]
            if horizontal <= 320 and 0 <= vertical_gap <= 750:
                candidates.append((vertical_gap, item))
        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0])
        return candidates[0][1]

    def choose_advice_button(self, items):
        buttons = [item for item in items if "劝劝他" in item["text"]]
        if not buttons:
            return None
        ranked = []
        for index, button in enumerate(buttons):
            option = self.option_for_button(button, items)
            option_text = option["text"] if option else ""
            danger = sum(1 for word in DANGER_WORDS if word in option_text)
            safe = sum(1 for word in SAFE_WORDS if word in option_text)
            ranked.append((danger, -safe, -index, button, option_text))
        ranked.sort(reverse=True)
        _, _, _, chosen, option_text = ranked[0]
        self.game_log("advice_choice", option=option_text, candidates=[row[4] for row in ranked])
        return chosen

    def run(self, max_seconds=1800):
        started = time.time()
        while time.time() - started < max_seconds:
            items, rect = self.read_screen()
            texts = [item["text"] for item in items]
            joined = " | ".join(texts)
            if joined != self.last_signature:
                self.game_log("state", texts=texts)
                self.last_signature = joined

            if any(keyword in joined for keyword in ("课程的学习已完成", "恭喜通关", "闯关成功")):
                self.game_log("completed")
                return "completed"
            if any(keyword in joined for keyword in ("安全验证", "拖动下方拼图", "验证码")):
                self.game_log("captcha")
                return "captcha"

            action = self.find_action(items)
            if action is None:
                action = self.choose_advice_button(items)
            if action is not None:
                same_recently = action["text"] == self.last_click_text and time.time() - self.last_click_at < 4.0
                if not same_recently:
                    self.click_item(action, rect)
                    time.sleep(1.8)
                    continue
            time.sleep(2.0)
        self.game_log("timeout")
        return "timeout"


def main():
    bot = FireGameBot()
    try:
        result = bot.run()
        print(f"RESULT={result}", flush=True)
    finally:
        bot.close()


if __name__ == "__main__":
    main()
