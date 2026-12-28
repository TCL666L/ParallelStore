
"""Open-Meteo 当前天气与按门店当地时间返回的日度数据。"""
import os
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlencode
from math import isfinite
from threading import Lock

import httpx

URL = "https://api.open-meteo.com/v1/forecast"
TIMEZONE = "Asia/Shanghai"
LOCAL = timezone(timedelta(hours=8))
# 门店为虚构样本。坐标是公开商圈地标附近的近似点。
LOCATIONS = {
    "bj-xidan": (39.910,116.374), "bj-wangjing": (39.998,116.480),
    "ec-xujiahui": (31.193,121.440), "ec-hubin": (30.254,120.166),
    "sc-tianhe": (23.137,113.325), "sc-nanshan": (22.532,113.925),
}
CODES = {
    0:("晴","晴"),1:("少云","晴"),2:("局部多云","多云"),3:("阴","多云"),
    45:("雾","雾"),48:("雾凇","雾"),51:("小毛毛雨","雨"),53:("毛毛雨","雨"),55:("强毛毛雨","雨"),
    56:("轻冻毛毛雨","雨"),57:("冻毛毛雨","雨"),61:("小雨","雨"),63:("中雨","雨"),65:("大雨","雨"),
    66:("轻冻雨","雨"),67:("冻雨","雨"),71:("小雪","雪"),73:("中雪","雪"),75:("大雪","雪"),
    77:("雪粒","雪"),80:("小阵雨","雨"),81:("阵雨","雨"),82:("强阵雨","雨"),85:("小阵雪","雪"),
    86:("大阵雪","雪"),95:("雷暴","雨"),96:("雷暴伴局部冰雹","雨"),99:("雷暴伴冰雹","雨"),
}


def windows_weather_request(url, params, timeout):
    # Windows 自带的 curl 使用系统 TLS，保留 HTTPS 和证书校验。
    executable = Path(os.environ.get("SystemRoot","C:/Windows")) / "System32" / "curl.exe"
    request = httpx.Request("GET",url,params=params)
    if not executable.is_file():
        raise httpx.ConnectError("Windows system curl is unavailable",request=request)
    try:
        completed = subprocess.run(
            [str(executable),"--disable","--proto","=https","--max-time","4","--connect-timeout","2",
             "--silent","--write-out","\n%{http_code}",url+"?"+urlencode(params)],
            capture_output=True,timeout=5,creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if completed.returncode:
            raise httpx.ConnectError("Windows system TLS request failed",request=request)
        data, status = completed.stdout.rsplit(b"\n",1)
        return httpx.Response(int(status),content=data,request=request)
    except subprocess.TimeoutExpired:
        raise httpx.ReadTimeout("Windows system TLS request timed out",request=request) from None
    except (OSError,ValueError):
        raise httpx.ConnectError("Windows system TLS unavailable",request=request) from None


class Weather:
    def __init__(self, request=None, clock=None):
        self.request = request or httpx.get
        self.fallback = windows_weather_request if request is None and os.name == 'nt' else self.request
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.cache = {}
        self.lock = Lock()

    def get_weather(self, store_id):
        lat, lon = LOCATIONS[store_id]
        queried = self.clock()
        day = queried.astimezone(LOCAL).date().isoformat()
        with self.lock:
            previous = self.cache.get(store_id)
        def valid(age):
            return previous and previous["local_date"] == day and (queried-datetime.fromisoformat(previous["fetched_at"])).total_seconds() <= age
        if valid(600):
            return {**previous, "status":"cache","queried_at":queried.isoformat(),"attempts":0}
        params = {"latitude":lat,"longitude":lon,"timezone":TIMEZONE,"forecast_days":1,
                  "current":"temperature_2m,precipitation,weather_code",
                  "daily":"temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max"}
        error = "天气接口不可用"
        for attempt in (1,2):
            try:
                transport = self.request if attempt==1 else self.fallback
                response = transport(URL, params=params, timeout=httpx.Timeout(4,connect=2))
                response.raise_for_status()
                data = response.json()
                current, daily = data["current"], data["daily"]
                if current["time"][:10] != day or daily["time"][0] != day or data["timezone"] != TIMEZONE:
                    raise ValueError("当地日期或时区不符")
                code = current["weather_code"]
                description, kind = CODES.get(code, ("未知天气编码",None))
                def finite(value):
                    return value if isinstance(value,(float,int)) and not isinstance(value,bool) and isfinite(value) else None
                result = {"source":"Open-Meteo","status":"live","query":params,"queried_at":queried.isoformat(),
                          "fetched_at":self.clock().isoformat(),"weather_time":current["time"],"local_date":day,
                          "timezone":TIMEZONE,"weekday":queried.astimezone(LOCAL).isoweekday(),
                          "weather_code":code,"description":description,"weather":kind,
                          "temperature":finite(current["temperature_2m"]),"precipitation":finite(current.get("precipitation")),
                          **{key:finite((daily.get(parameter) or [None])[0]) for key,parameter in (
                              ("max_temperature","temperature_2m_max"),("min_temperature","temperature_2m_min"),
                              ("rain_mm","precipitation_sum"),("rain_probability","precipitation_probability_max"))},
                          "attempts":attempt,"transport":"Windows system TLS" if transport is windows_weather_request else "HTTP client"}
                with self.lock:
                    self.cache[store_id]=result
                return result
            except httpx.HTTPStatusError as exc:
                error = f"天气接口 HTTP {exc.response.status_code}"
                if 400 <= exc.response.status_code < 500 and exc.response.status_code != 429:
                    break
            except (httpx.RequestError, KeyError, IndexError, ValueError, TypeError) as exc:
                error = "天气请求超时" if isinstance(exc,httpx.TimeoutException) else "天气连接失败或返回无效"
        if valid(3600):
            return {**previous,"status":"fallback_cache","queried_at":queried.isoformat(),"attempts":attempt,"error":error}
        return {"source":"Open-Meteo","status":"unavailable","query":params,"queried_at":queried.isoformat(),
                "fetched_at":None,"weather_time":None,"local_date":day,"timezone":TIMEZONE,
                "weekday":queried.astimezone(LOCAL).isoweekday(),"error":error,"attempts":attempt}
