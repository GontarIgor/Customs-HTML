@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo === Карточки товаров DNS: остановка ===
docker compose down
if errorlevel 1 goto :fail
echo Сервис остановлен. Готовые карточки и шапки сохранены, снова запустить: start.bat
echo.
pause
exit /b 0
:fail
echo ОШИБКА: не удалось остановить. Проверьте, что Docker Desktop запущен.
echo.
pause
exit /b 1
