"""环境变量读取。所有采集目标都可通过 .env 配置，缺项时该采集器自动跳过。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# config.py 位于 server/app/，parent.parent 即 server/ 目录
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


PORT = _int("PORT", 8788)
PANEL_TOKEN = os.getenv("PANEL_TOKEN", "").strip()

_sock = os.getenv("DOCKER_SOCK", "/var/run/docker.sock").strip()
DOCKER_SOCK = "" if _sock.lower() in ("", "none", "0") else _sock

QBIT_URL = os.getenv("QBIT_URL", "").strip().rstrip("/")
QBIT_USER = os.getenv("QBIT_USER", "").strip()
QBIT_PASSWORD = os.getenv("QBIT_PASSWORD", "").strip()

JELLYFIN_URL = os.getenv("JELLYFIN_URL", "").strip().rstrip("/")
JELLYFIN_KEY = os.getenv("JELLYFIN_KEY", "").strip()

NET_CAP = _float("NET_CAP", 125.0)
SOC_TEMP_FILE = os.getenv("SOC_TEMP_FILE", "").strip()
RAID_LABEL = os.getenv("RAID_LABEL", "").strip()
CACHE_MS = _int("CACHE_MS", 1200)
SNAPSHOT_INTERVAL = _int("SNAPSHOT_INTERVAL", 3)

# ---- 紫微斗数：转调本机已做好的只读 API 服务（work/server.js）----
# 留空则回退到 content.json 里的静态示例
ZIWEI_API = os.getenv("ZIWEI_API", "").strip().rstrip("/")
ZIWEI_DATE = os.getenv("ZIWEI_DATE", "").strip()          # 公历生日 YYYY-M-D
ZIWEI_HOUR = _int("ZIWEI_HOUR", 7)                        # 时辰序号 0..12，默认未时
ZIWEI_GENDER = os.getenv("ZIWEI_GENDER", "男").strip()    # 男/女
ZIWEI_SIHUA = os.getenv("ZIWEI_SIHUA", "feixing").strip() # quanshu/feixing/zhongzhou

# ---- 天气：Open-Meteo 免 key；留空经纬度则不采集 ----
WEATHER_LAT = _float("WEATHER_LAT", 22.54)   # 默认深圳
WEATHER_LON = _float("WEATHER_LON", 114.06)
WEATHER_CITY = os.getenv("WEATHER_CITY", "Shenzhen, CN").strip()
WEATHER_ENABLE = os.getenv("WEATHER_ENABLE", "1").strip() not in ("0", "false", "no")

# ---- 系统升级检测：非 Linux 自动跳过 ----
UPDATES_ENABLE = os.getenv("UPDATES_ENABLE", "1").strip() not in ("0", "false", "no")

# ---- 音乐：OpenSubsonic / Navidrome；留空则回退 content.json ----
MUSIC_API = os.getenv("MUSIC_API", "").strip().rstrip("/")
MUSIC_USER = os.getenv("MUSIC_USER", "").strip()
MUSIC_KEY = os.getenv("MUSIC_KEY", "").strip()

# ---- 游戏：ES-DE gamelist.xml 根目录；留空则回退 content.json ----
ESDE_ROOT = os.getenv("ESDE_ROOT", "").strip()

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
WEB_DIST = BASE_DIR.parent / "web" / "dist"  # server/ 的上一级是项目根
