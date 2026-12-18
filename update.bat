@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo === Карточки товаров DNS: обновление ===
if not exist ".git" goto :zip
where git >nul 2>&1
if errorlevel 1 goto :zip
git pull --ff-only
if errorlevel 1 goto :pull_failed
call "%~dp0start.bat"
exit /b %errorlevel%

:zip
echo Папка скачана архивом, а не через git. Чтобы обновить:
echo 1. Скачайте свежий архив: https://github.com/GontarIgor/Customs-HTML/archive/refs/heads/main.zip
echo 2. Распакуйте его поверх этой папки с заменой файлов.
echo 3. Запустите start.bat.
echo Карточки и шапки хранятся в Docker и при обновлении не пропадут.
echo.
pause
exit /b 1

:pull_failed
echo ОШИБКА: git pull не удался. Возможно, файлы в папке изменены вручную.
echo.
pause
exit /b 1
