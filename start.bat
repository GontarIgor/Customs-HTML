@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Порт на этом ПК. Сервис слушает только этот компьютер (127.0.0.1).
rem Чтобы открыть доступ коллегам по сети, запустите: set HOST_BIND=0.0.0.0 и затем start.bat
set "HOST_PORT=53085"
if not defined HOST_BIND set "HOST_BIND=127.0.0.1"
set "URL=http://localhost:%HOST_PORT%/"

echo === Карточки товаров DNS: запуск ===
echo.

where docker >nul 2>&1
if errorlevel 1 goto :no_docker

docker info >nul 2>&1
if not errorlevel 1 goto :docker_ok
echo Docker Desktop не запущен, запускаю...
if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
set /a N=0
:wait_docker
timeout /t 5 /nobreak >nul
docker info >nul 2>&1
if not errorlevel 1 goto :docker_ok
set /a N+=1
if %N% lss 36 goto :wait_docker
echo ОШИБКА: Docker Desktop не запустился за 3 минуты. Запустите его вручную и повторите.
goto :fail

:docker_ok
docker compose version >nul 2>&1
if errorlevel 1 goto :no_compose

echo Сборка образа. В первый раз это займёт 10-20 минут, дальше - секунды.
if exist "certs\proxy-ca.crt" goto :build_ca
docker compose build
if errorlevel 1 goto :build_failed
goto :up

:build_ca
echo Найден certs\proxy-ca.crt - собираю с сертификатом корпоративного прокси.
docker build --secret id=build_ca,src=certs\proxy-ca.crt -t dns-cards:1.0 .
if errorlevel 1 goto :build_failed

:up
docker compose up -d
if errorlevel 1 goto :fail

echo.
echo Жду готовности сервиса...
set /a N=0
:wait_health
curl.exe -s -f --noproxy "*" -o nul http://127.0.0.1:%HOST_PORT%/health
if not errorlevel 1 goto :ready
set /a N+=1
if %N% geq 60 goto :not_ready
timeout /t 3 /nobreak >nul
goto :wait_health

:ready
echo.
echo Готово: %URL%
start "" "%URL%"
echo Остановить: stop.bat. Данные сохраняются между запусками.
echo.
pause
exit /b 0

:not_ready
echo ОШИБКА: сервис не ответил за 3 минуты. Последние строки журнала:
docker compose logs --tail 40 dns-cards
goto :fail

:no_docker
echo ОШИБКА: Docker не найден.
echo Установите Docker Desktop: https://www.docker.com/products/docker-desktop/
echo На Windows нужен режим WSL2. После установки перезагрузите ПК и запустите start.bat снова.
goto :fail

:no_compose
echo ОШИБКА: нет команды docker compose. Обновите Docker Desktop.
goto :fail

:build_failed
echo ОШИБКА сборки образа.
echo Если в сети корпоративный прокси с подменой сертификатов, положите его корневой
echo сертификат в папку certs под именем proxy-ca.crt и запустите start.bat снова.

:fail
echo.
pause
exit /b 1
