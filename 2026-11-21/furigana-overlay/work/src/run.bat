@echo off
rem 双击本文件即可启动覆盖层。
rem chcp 65001 只是为了控制台里的中文日志不乱码。
chcp 65001 >nul
cd /d "%~dp0"
python main.py
rem 程序退出后停一下，方便看到报错信息（双击运行时窗口不会瞬间消失）
pause
