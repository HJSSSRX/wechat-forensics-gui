# -*- coding: utf-8 -*-
"""微信取证分析系统 —— 桌面端入口（PySide6）。

安装后由「微信取证分析系统」启动器运行；开发环境直接使用 runtime\\pythonw.exe。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    from app.main_window import run
except ImportError as e:
    print("运行环境不完整：", e)
    print("请重新运行安装程序修复（案件、报告和密钥数据会保留）。")
    raise SystemExit(2)

if __name__ == "__main__":
    page = ""
    if "--page" in sys.argv:
        i = sys.argv.index("--page")
        page = sys.argv[i + 1] if i + 1 < len(sys.argv) else ""
    show_images = "--show-images" in sys.argv
    raise SystemExit(run(page, show_images))
