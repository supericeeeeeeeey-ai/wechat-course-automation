# WeChat Course Automation

一个实验性的 Windows 桌面自动化工具，通过 UI Automation、截图和本地 OCR 识别课程页面中的按钮与状态，用于页面操作流程测试和重复交互研究。

## 状态

该项目是探索性原型，不是成熟产品。不同版本的微信、课程页面结构和系统缩放比例都可能导致识别失败。

## 文件

- course_bot.py：窗口定位、截图、OCR、点击与状态识别基类。
- fire_game_bot.py：带 OCR 的交互页面实验。
- full_bot.py：课程流程状态机原型。
- token_meter.py：从本地 Codex 会话统计 token 用量和费用的辅助脚本。

## 安装

创建虚拟环境并安装依赖：

    python -m venv .venv
    .venv\Scripts\activate
    pip install -r requirements.txt

运行前需要先打开目标课程窗口，并确认系统缩放、窗口尺寸和 OCR 环境一致。

## 使用边界

- 仅用于你有权访问和操作的课程页面。
- 不包含登录绕过、验证码绕过、协议逆向或账号数据。
- 不代表课程完成结果，不应替代真实学习。

## 已知限制

- 依赖 Windows UI Automation 与 OCR。
- 元素位置和页面结构变化后需要重新适配。
- 未覆盖所有题型和页面状态。
