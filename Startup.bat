@echo off
rem = r"""
setlocal
title IoT Health Monitor
cd /d "%~dp0Backend" || goto failed
if not exist "..\Dashboard\index.html" (
    echo Thieu file Dashboard\index.html.
    goto failed
)
if not exist ".env" (
    echo Thieu file Backend\.env chua cau hinh PostgreSQL va MQTT.
    goto failed
)

echo Dang kiem tra moi truong Python...
set "PY=venv\Scripts\python.exe"
"%PY%" --version >nul 2>&1
if errorlevel 1 (
    echo Dang tao lai moi truong Backend\venv...
    python -m venv venv || py -3 -m venv venv || goto failed
)
rem Python -x skips the first line and reads this batch block as a string.
"%PY%" -x -u "%~f0" %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo Khong khoi dong duoc. Kiem tra thong bao loi o tren.
if /i not "%~1"=="--check" pause
exit /b 1
"""

import asyncio
import base64
import getpass
import os
import shutil
import socket
import subprocess
import sys
import time
import winreg
from contextlib import asynccontextmanager, nullcontext
from functools import partial
from http.client import HTTPConnection, HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from threading import Thread

packages = ("fastapi", "uvicorn", "sqlalchemy", "psycopg2", "pydantic_settings",
            "paho", "dotenv", "websockets", "serial", "python_multipart")
if any(find_spec(name) is None for name in packages):
    print("Dang cai thu vien con thieu...")
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "-r", "requirements.txt"], check=True)

import psycopg2
import uvicorn
from dotenv import set_key

sys.path.insert(0, os.getcwd())
from app.config import settings

LOCAL = ("localhost", "127.0.0.1", "::1")
URL = "http://localhost:5500/"
CHECK = "--check" in sys.argv


def available(host, port):
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def ensure_service(host, port, name):
    if available(host, port):
        return
    if host in LOCAL:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as key:
            services = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
        matches = [s for s in services if s.lower() == name or s.lower().startswith(name + "-")]
        if len(matches) == 1:
            print("Dang bat dich vu", matches[0])
            subprocess.run(["sc.exe", "start", matches[0]])
            for _ in range(20):
                if available(host, port):
                    return
                time.sleep(0.5)
    sys.exit(f"Khong ket noi duoc {name} tai {host}:{port}. Kiem tra Services va Backend\\.env.")


def listening_processes(port):
    output = subprocess.check_output(["netstat.exe", "-ano"], text=True, errors="replace")
    return {
        int(fields[4])
        for line in output.splitlines()
        if len(fields := line.split()) == 5
        and fields[0] == "TCP"
        and fields[1].endswith(f":{port}")
        and fields[3] == "LISTENING"
        and fields[4].isdigit()
    }


def release_mqtt_port(port):
    owners = listening_processes(port)
    if not owners:
        return
    if owners & {0, 4, os.getpid()}:
        sys.exit(f"Cong TCP {port} dang do tien trinh he thong hoac KhoiDong giu.")

    for pid in sorted(owners):
        if pid in listening_processes(port):
            print(f"Dang dung PID {pid} dang lang nghe TCP {port}...")
            subprocess.run(["taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)

    remaining = owners & listening_processes(port)
    if remaining:
        print(f"Chon Yes trong hop thoai UAC de giai phong TCP {port}.")
        pids = ",".join(str(pid) for pid in sorted(remaining))
        # Recheck port ownership after elevation in case a PID has exited.
        command = (
            "$ErrorActionPreference = 'Stop'\n"
            f"$owners = @(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq {port} "
            "| Select-Object -ExpandProperty OwningProcess -Unique)\n"
            f"foreach ($owner in @({pids})) {{\n"
            "    if ($owners -contains $owner) { Stop-Process -Id $owner -Force }\n"
            "}\n"
        )
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        elevate = (
            "$ErrorActionPreference = 'Stop'; "
            "$powershell = Join-Path $PSHOME 'powershell.exe'; "
            "$process = Start-Process -FilePath $powershell -Verb RunAs -WindowStyle Hidden "
            "-Wait -PassThru "
            f"-ArgumentList '-NoProfile -NonInteractive -EncodedCommand {encoded}'; "
            "exit $process.ExitCode"
        )
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", elevate])

    for _ in range(20):
        remaining = listening_processes(port)
        if not remaining:
            return
        time.sleep(0.25)
    pids = ", ".join(str(pid) for pid in sorted(remaining))
    sys.exit(f"Khong giai phong duoc TCP {port}. PID dang lang nghe: {pids}.")


@asynccontextmanager
async def run_mosquitto():
    config = Path("my_mosquitto.conf").resolve()
    if not config.is_file():
        sys.exit(f"Khong tim thay file cau hinh Mosquitto: {config}")

    executable = shutil.which("mosquitto.exe")
    if executable is None:
        installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Mosquitto" / "mosquitto.exe"
        if not installed.is_file():
            sys.exit("Khong tim thay mosquitto.exe. Kiem tra cai dat Mosquitto va PATH.")
        executable = str(installed)

    host, port = settings.MQTT_BROKER, settings.MQTT_PORT
    if not CHECK and port == 1883:
        await asyncio.to_thread(release_mqtt_port, port)
    if available(host, port):
        sys.exit(f"Dia chi MQTT {host}:{port} dang duoc su dung. "
                 "Dung broker cu hoac ung dung dang giu cong roi chay lai KhoiDong.bat.")

    print(f"Dang chay Mosquitto voi {config}")
    broker = await asyncio.create_subprocess_exec(executable, "-c", str(config), "-v", cwd=config.parent)
    try:
        for _ in range(40):
            if broker.returncode is not None:
                break
            if await asyncio.to_thread(available, host, port):
                # A later listener can still fail after the first socket opens.
                await asyncio.sleep(0.2)
                if broker.returncode is None:
                    break
            await asyncio.sleep(0.25)
        if broker.returncode is not None:
            sys.exit(f"Mosquitto da dung (ma {broker.returncode}). "
                     "Xem loi o tren va kiem tra IP cua cac listener. "
                     "Neu dung 192.168.137.1, hay bat Mobile hotspot truoc.")
        if not await asyncio.to_thread(available, host, port):
            sys.exit(f"Mosquitto chua lang nghe tai {host}:{port}. "
                     "Kiem tra my_mosquitto.conf va Backend\\.env.")
        yield
    finally:
        if broker.returncode is None:
            broker.terminate()
        await broker.wait()


def check_database():
    password = settings.DB_PASSWORD
    options = dict(host=settings.DB_HOST, port=settings.DB_PORT, user=settings.DB_USER,
                   connect_timeout=5)
    while True:
        try:
            psycopg2.connect(**options, password=password, dbname=settings.DB_NAME).close()
            break
        except psycopg2.OperationalError as error:
            if (settings.DB_HOST in LOCAL and settings.DB_NAME == "iot_health"
                    and 'database "iot_health" does not exist' in str(error) and not CHECK):
                print("Dang tao co so du lieu iot_health tren may nay...")
                conn = psycopg2.connect(**options, password=password, dbname="postgres")
                try:
                    conn.autocommit = True
                    with conn.cursor() as cursor:
                        cursor.execute("CREATE DATABASE iot_health")
                finally:
                    conn.close()
                continue
            if CHECK or "password authentication failed" not in str(error):
                sys.exit(str(error))
            print(f"Sai mat khau PostgreSQL cho {settings.DB_USER} tren {settings.DB_HOST}.")
            password = getpass.getpass("Nhap mat khau de luu vao Backend\\.env (Enter de huy): ")
            if not password:
                sys.exit(1)
    if password != settings.DB_PASSWORD:
        settings.DB_PASSWORD = password
        set_key(".env", "DB_PASSWORD", password)


def serves(port, marker):
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/")
        response = conn.getresponse()
        return response.status == 200 and marker in response.read(8192)
    except (OSError, HTTPException):
        return False
    finally:
        conn.close()


def open_dashboard():
    print("Dashboard:", URL)
    if not CHECK:
        try:
            os.startfile(f"microsoft-edge:{URL}")
        except OSError:
            print("Khong mo duoc Microsoft Edge. Hay mo", URL, "trong Edge.")


async def main():
    api = serves(8000, b"IoT Health Monitor Backend is running")
    dashboard = serves(5500, b"IoT Health Monitor Dashboard")
    if api and dashboard:
        open_dashboard()
        return
    for port, running in [(8000, api), (5500, dashboard)]:
        if not running and available("127.0.0.1", port):
            sys.exit(f"Cong {port} dang bi ung dung khac su dung.")

    if not api:
        ensure_service(settings.DB_HOST, settings.DB_PORT, "postgresql")
    async with (nullcontext() if api else run_mosquitto()):
        await run_servers(api, dashboard)


async def run_servers(api, dashboard):
    if not api:
        check_database()
        server = uvicorn.Server(uvicorn.Config("app.main:app", host="127.0.0.1",
                                              port=8000, timeout_graceful_shutdown=2))
        task = asyncio.create_task(server.serve())
        while not server.started:
            if task.done():
                await task
                sys.exit("Backend khoi dong that bai.")
            await asyncio.sleep(0.1)

    if not dashboard:
        handler = partial(SimpleHTTPRequestHandler, directory=str(Path.cwd().parent / "Dashboard"))
        web = ThreadingHTTPServer(("127.0.0.1", 5500), handler)
        Thread(target=web.serve_forever, daemon=True).start()
    if not (await asyncio.to_thread(serves, 8000, b"IoT Health Monitor Backend is running")
            and await asyncio.to_thread(serves, 5500, b"IoT Health Monitor Dashboard")):
        sys.exit("Backend hoac Dashboard khong phan hoi.")
    open_dashboard()
    if CHECK:
        if not api:
            server.should_exit = True
            await task
        return
    print("Backend: http://127.0.0.1:8000/docs")
    print("Giu cua so nay trong khi su dung. Nhan Ctrl+C de dung.")
    if api:
        await asyncio.Event().wait()
    else:
        await task


try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
