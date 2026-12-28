@echo off
chcp 65001 >nul
echo === 安装依赖 ===
pip install -r requirements.txt
if errorlevel 1 goto :fail

echo === 打包单文件 exe ===
pyinstaller --noconfirm --onefile --windowed --noupx --name "图片无损扩容助手" app.py
if errorlevel 1 goto :fail

echo === 完成，产物在 dist\ 目录 ===
pause
exit /b 0

:fail
echo === 打包失败 ===
pause
exit /b 1
