from __future__ import annotations

import json
import re
import time
from itertools import combinations

from course_bot import CourseBot


def grams(text: str, n: int = 2):
    clean = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
    return {clean[i : i + n] for i in range(max(0, len(clean) - n + 1))}


class FullBot(CourseBot):
    def __init__(self, hwnd=None, output_dir="work/screens/full"):
        super().__init__(hwnd=hwnd, output_dir=output_dir)

    def quiz_state(self):
        options = []
        texts = []
        for element in self.app.descendants():
            try:
                info = element.element_info
                cls = info.class_name or ""
                name = (element.window_text() or "").strip()
                if info.control_type in ("RadioButton", "CheckBox") and "aq-item-sl" in cls:
                    options.append(
                        {
                            "type": info.control_type,
                            "name": name,
                            "element": element,
                            "top": info.rectangle.top,
                        }
                    )
                elif info.control_type == "Text" and name:
                    texts.append(name)
            except Exception:
                pass
        options.sort(key=lambda item: item["top"])
        option_names = {item["name"] for item in options}
        candidates = [
            text
            for text in texts
            if text not in option_names
            and len(text) >= 6
            and not text.isdigit()
            and "单选" not in text
            and "多选" not in text
            and "点击确定" not in text
            and "知识问答" not in text
            and "拖动" not in text
        ]
        questions = [text for text in candidates if "？" in text or "?" in text]
        question = max(questions or candidates, key=len) if candidates else ""
        mode = "多选" if any(text == "多选" for text in texts) else "单选" if any(text == "单选" for text in texts) else ""
        return question, options, mode

    def quiz_confirm(self):
        for element in self.app.descendants():
            try:
                info = element.element_info
                if info.control_type == "Hyperlink" and "btn-aq" in (info.class_name or ""):
                    return element
            except Exception:
                pass
        return None

    def ocr_screen_items(self, image):
        width, height = image.size
        crop_box = (int(width * 0.30), int(height * 0.05), int(width * 0.70), height)
        crop = image.crop(crop_box)
        result, _ = self.ocr(crop)
        items = []
        for line in result or []:
            points, text, score = line
            if float(score) < 0.45:
                continue
            xs = [int(point[0]) for point in points]
            ys = [int(point[1]) for point in points]
            items.append(
                {
                    "text": text.strip(),
                    "center": [
                        int(crop_box[0] + (min(xs) + max(xs)) / 2),
                        int(crop_box[1] + (min(ys) + max(ys)) / 2),
                    ],
                }
            )
        items.sort(key=lambda item: (item["center"][1], item["center"][0]))
        return items

    def click_ocr_text(self, keywords):
        image, rect = self.grab()
        for item in self.ocr_screen_items(image):
            if any(keyword in item["text"] for keyword in keywords):
                self.click_screen(rect.left + item["center"][0], rect.top + item["center"][1])
                self.log("ocr_text_clicked", text=item["text"])
                return True
        return False

    def similarity(self, text: str):
        content = " ".join(self.lesson_texts)
        content_grams = grams(content)
        option_grams = grams(text)
        if not option_grams:
            return 0.0
        return len(option_grams & content_grams) / len(option_grams)

    def choose_options(self, question, options, similarities, mode=""):
        names = [item["name"] for item in options]
        for index, name in enumerate(names):
            if any(keyword in name for keyword in ["以上都是", "以上均", "全部都是", "以上全部"]):
                return [index]
        negative = any(keyword in question for keyword in ["不正确", "错误", "不属于", "不包括", "不宜", "不应", "做法不"])
        multi = mode == "多选" or (not mode and any(item["type"] == "CheckBox" for item in options))
        if multi:
            if negative:
                chosen = [i for i, score in enumerate(similarities) if score <= 0.20]
                if not chosen:
                    chosen = [min(range(len(similarities)), key=lambda i: similarities[i])]
            else:
                max_score = max(similarities) if similarities else 0.0
                threshold = max(0.30, max_score * 0.55)
                chosen = [i for i, score in enumerate(similarities) if score >= threshold]
                if not chosen:
                    order = sorted(range(len(similarities)), key=lambda i: similarities[i], reverse=True)
                    chosen = order[: max(1, (len(order) + 1) // 2)]
        else:
            if negative:
                chosen = [min(range(len(similarities)), key=lambda i: similarities[i])]
            else:
                chosen = [max(range(len(similarities)), key=lambda i: similarities[i])]
        return chosen

    def candidate_choices(self, question, options, similarities, mode=""):
        names = [item["name"] for item in options]
        special = [index for index, name in enumerate(names) if any(
            keyword in name for keyword in ["以上都是", "以上均", "全部都是", "以上全部"]
        )]
        negative = any(keyword in question for keyword in ["不正确", "错误", "不属于", "不包括", "不宜", "不应", "做法不"])
        multi = mode == "多选" or (not mode and any(item["type"] == "CheckBox" for item in options))
        scored = [1.0 - score for score in similarities] if negative else similarities
        if special:
            primary = (special[0],)
        else:
            primary = tuple(self.choose_options(question, options, similarities, mode))
        candidates = [primary]
        if multi:
            count = len(options)
            if count <= 6:
                raw = []
                for size in range(1, count + 1):
                    for combo in combinations(range(count), size):
                        raw.append((sum(scored[index] for index in combo), -abs(size - len(primary)), combo))
                raw.sort(reverse=True)
                candidates.extend(combo for _, _, combo in raw)
            else:
                order = sorted(range(count), key=lambda index: scored[index], reverse=True)
                candidates.extend((index,) for index in order)
        else:
            order = sorted(range(len(options)), key=lambda index: scored[index], reverse=True)
            candidates.extend((index,) for index in order)
        unique = []
        seen = set()
        for combo in candidates:
            key = tuple(sorted(combo))
            if key and key not in seen:
                seen.add(key)
                unique.append(key)
        return unique

    def solve_quiz(self, max_questions=8):
        attempts = 0
        attempted = {}
        while attempts < max_questions:
            attempts += 1
            question, options, mode = self.quiz_state()
            if not options:
                for element in self.app.descendants():
                    try:
                        if "返回列表" in (element.window_text() or ""):
                            self.log("quiz_finished")
                            return "quiz_finished"
                    except Exception:
                        pass
                time.sleep(1.0)
                continue
            if not self.lesson_texts:
                self.log("quiz_no_content", question=question)
            similarities = [self.similarity(item["name"]) for item in options]
            candidates = self.candidate_choices(question, options, similarities, mode)
            tried = attempted.setdefault(question, set())
            chosen = next((list(combo) for combo in candidates if combo not in tried), list(candidates[-1]))
            details = [
                {"name": item["name"], "type": item["type"], "score": round(score, 4), "chosen": index in chosen}
                for index, (item, score) in enumerate(zip(options, similarities))
            ]
            self.log("quiz_question", question=question, mode=mode, options=details, chosen=chosen)
            for index in chosen:
                item = options[index]
                try:
                    if item["type"] == "RadioButton":
                        item["element"].select()
                    else:
                        item["element"].click_input()
                except Exception as exc:
                    self.log("quiz_select_error", option=item["name"], error=repr(exc))
                time.sleep(0.3)
            time.sleep(0.5)
            confirm = self.quiz_confirm()
            if confirm is not None:
                try:
                    confirm.invoke()
                    self.log("quiz_confirm_clicked", question=question, method="uia")
                except Exception as exc:
                    self.log("quiz_confirm_error", error=repr(exc))
                    return "quiz_confirm_error"
            else:
                if not self.click_ocr_text(("点击确定", "确定", "提交答案", "提交")):
                    self.log("quiz_confirm_missing", question=question)
                    return "quiz_confirm_missing"
                self.log("quiz_confirm_clicked", question=question, method="ocr")
            time.sleep(1.5)
            image, _ = self.grab()
            feedback_items = self.ocr_screen_items(image)
            feedback = " ".join(item["text"] for item in feedback_items)
            if any(keyword in feedback for keyword in ("返回重选", "重新选择", "错答解析", "回答错误", "答错啦")):
                tried.add(tuple(sorted(chosen)))
                self.log("quiz_wrong", question=question, chosen=chosen, feedback=feedback)
                if not self.click_ocr_text(("返回重选", "重新选择", "返回重答")):
                    self.log("quiz_retry_missing", question=question)
                    return "quiz_retry_missing"
                time.sleep(1.8)
                continue
            time.sleep(2.3)
            new_question, new_options, _ = self.quiz_state()
            if new_question and new_question != question:
                continue
            if not new_options:
                time.sleep(2.0)
                continue
            time.sleep(2.0)
        return "quiz_limit"

    def run_lesson(self):
        self.lesson_texts = []
        result = self.run_until_test()
        self.log("lesson_result", result=result, lesson_texts=len(self.lesson_texts))
        if result != "test":
            return result
        if not self.invoke_hyperlink("btn-ce"):
            self.log("test_start_missing")
            return "test_start_missing"
        self.log("test_started")
        time.sleep(2.0)
        quiz_result = self.solve_quiz()
        self.log("quiz_result", result=quiz_result)
        return quiz_result

    def open_next_lesson(self):
        for element in self.app.descendants():
            try:
                info = element.element_info
                name = element.window_text() or ""
                if info.control_type == "Hyperlink" and "comment-wklist-item" in (info.class_name or "") and "下一课" in name:
                    element.invoke()
                    self.log("next_lesson_clicked", name=name)
                    time.sleep(2.5)
                    return True
            except Exception:
                pass
        return False


def main():
    bot = FullBot()
    try:
        result = bot.run_lesson()
        print(result)
    finally:
        bot.close()


if __name__ == "__main__":
    main()
