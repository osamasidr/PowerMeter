# -*- coding: utf-8 -*-
"""
عدّاد كهربا اللابتوب - يحسب كم كيلوواط ساعة (kWh) بيسحب اللابتوب من الحيط كل يوم.

كيف بيحسب:
  * على البطارية: ويندوز بيعطي معدّل التفريغ الحقيقي (واط) = صرف الجهاز كله بالضبط
    (شاشة ومعالج وكل إشي). هاد ما بيتسحب من الحيط هلّأ، بيتسحب بعدين وقت الشحن،
    فما منعدّه مرتين، بس منستعمله نعاير (نصحّح) تقدير "باقي القطع".
  * على الشاحن: السحب من الحيط = (صرف الجهاز + اللي داخل عالبطارية) ÷ كفاءة الشاحن.
    صرف الجهاز = واط المعالج وكرت الشاشة من LibreHardwareMonitor + باقي القطع (المُعاير).

LibreHardwareMonitor: شغّله كـ Administrator وفعّل Options > Remote Web Server > Run
"""
import os
import sys

if sys.platform.startswith("win") and hasattr(os, "add_dll_directory"):
    # بايثون المرفق مع PowerMeter.exe: مكتبات tcl/tk و ffi بمجلدات DLLs و Library\bin
    for _d in ("DLLs", os.path.join("Library", "bin")):
        _p = os.path.join(sys.prefix, _d)
        if os.path.isdir(_p):
            try:
                os.add_dll_directory(_p)
            except OSError:
                pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_VENDOR = os.path.join(_HERE, "vendor")
if os.path.isdir(_VENDOR):
    sys.path.insert(0, _VENDOR)      # openpyxl و pystray مرفقين مع البرنامج (بايثون صافي)

import ctypes
import json
import math
import os
import sys
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta

import tkinter as tk
from tkinter import messagebox, ttk

try:
    import psutil
except ImportError:
    psutil = None

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
DATA_PATH = os.path.join(APP_DIR, "usage.json")
CALIB_PATH = os.path.join(APP_DIR, "calibration.json")

DEFAULT_CONFIG = {
    "lhm_url": "http://localhost:8085/data.json",
    "sample_seconds": 2,
    "other_parts_watts": 8,       # شاشة اللابتوب + SSD + رامات + واي فاي (بيتصحّح لحاله من البطارية)
    "external_monitor_watts": 0,  # إذا موصّل شاشة خارجية على الكهرباء، حط واطها
    "charger_efficiency": 0.88,   # كفاءة شاحن اللابتوب
    "price_per_kwh": 37,
    "currency": "شيكل",
    "fallback_cpu_watts": 28,
    "arabic_fix": "auto",         # إذا العربي طالع مقلوب: "on"، وإذا طالع مقلوب بعد التصليح: "off"
    "monthly_alerts": [100],      # إشعار لما تكلفة الشهر توصل هالمبالغ (شيكل)
    "high_watts": 0,              # فوق كم واط بيعتبر الاستهلاك عالي (0 = تلقائي حسب معدّلك)
    "saver_brightness": 40,       # الإضاءة (%) لما تضغط «خفّف الإضاءة»
    "app_sample_seconds": 5,
    "report_name": "",   # الاسم اللي بيطلع براس تقرير الـ PDF
    "report_charts": ["hour", "day"],   # الرسوم بالتقرير: hour / day / month
    "daily_reports": True,       # آخر كل يوم بينحفظ تقرير PDF لحاله
    "currency": "ILS",           # عملة الأسعار
    "high_notify": True,         # إشعار لما يكون الاستهلاك عالي
    "alert_sound": True,         # صوت لما توصل الحد الشهري
    "count_battery_charging": True,
    "latin_digits": True,        # كل الأرقام بالإنجليزي (123) مش (١٢٣)
    "advanced_view": False,      # الخيارات المتقدمة مفتوحة أو مخفية
    "theme": "dark",             # dark أو light
    "language": "ar",            # ar أو en
    "projection_hours": 24,      # كم ساعة كهربا باليوم بالتوقعات (6، 8، أو أي رقم من 1 لـ 24)   # الكهرباء اللي داخلة عالبطارية وقت الشحن بتنحسب (بتنسحب من المولد)
    "reports_dir": "",           # مجلد التقارير اليومية (فاضي = «التقارير اليومية» جنب البرنامج)
}

CPU_KEYS = ["package", "cpu total", "total"]
GPU_KEYS = ["board", "package", "gpu power", "total", "power"]


# ---------------------------------------------------------------- ملفات
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    if not os.path.exists(CONFIG_PATH):
        save_json(CONFIG_PATH, cfg)
    return cfg


# ---------------------------------------------------------------- ويندوز بدون مكتبات خارجية
# كل إشي هون بـ ctypes اللي جاي مع بايثون (موقّع)، عشان Smart App Control ما يمنع البرنامج.
from ctypes import wintypes  # noqa: E402
import struct  # noqa: E402

IS_WIN = sys.platform.startswith("win")


class SYSTEM_BATTERY_STATE(ctypes.Structure):
    _fields_ = [("AcOnLine", ctypes.c_ubyte), ("BatteryPresent", ctypes.c_ubyte),
                ("Charging", ctypes.c_ubyte), ("Discharging", ctypes.c_ubyte),
                ("Spare1", ctypes.c_ubyte * 3), ("Tag", ctypes.c_ubyte),
                ("MaxCapacity", ctypes.c_uint32), ("RemainingCapacity", ctypes.c_uint32),
                ("Rate", ctypes.c_int32), ("EstimatedTime", ctypes.c_uint32),
                ("DefaultAlert1", ctypes.c_uint32), ("DefaultAlert2", ctypes.c_uint32)]


def native_battery_rates():
    """معدّل الشحن والتفريغ بالواط من ويندوز مباشرة (CallNtPowerInformation)."""
    st = SYSTEM_BATTERY_STATE()
    r = ctypes.windll.powrprof.CallNtPowerInformation(5, None, 0, ctypes.byref(st), ctypes.sizeof(st))
    if r != 0 or not st.BatteryPresent or st.Rate in (-2147483648, 0):
        return 0.0, 0.0
    rate = st.Rate / 1000.0      # mW -> W  (سالب = تفريغ)
    return (rate, 0.0) if rate > 0 else (0.0, -rate)


class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]


def _ft(f):
    return (f.hi << 32) | f.lo


_last_sys_times = None


def cpu_load():
    """نسبة استخدام المعالج من 0 لـ 1."""
    global _last_sys_times
    if IS_WIN:
        idle, kern, user = _FILETIME(), _FILETIME(), _FILETIME()
        if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
            cur = (_ft(idle), _ft(kern) + _ft(user))
            prev, _last_sys_times = _last_sys_times, cur
            if prev and cur[1] > prev[1]:
                total = cur[1] - prev[1]
                return max(0.0, min(1.0, 1 - (cur[0] - prev[0]) / total))
        return 0.3
    if psutil:
        return psutil.cpu_percent(interval=None) / 100.0
    return 0.3


# ---------- عدّادات الأداء (PDH)
class _PDH_VALUE(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


class _PDH_ITEM(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _PDH_VALUE)]


class Pdh:
    FMT_DOUBLE = 0x200
    MORE_DATA = 0x800007D2

    def __init__(self):
        self.dll = ctypes.WinDLL("pdh")
        for fn in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW"):
            getattr(self.dll, fn).restype = ctypes.c_uint32
        self.q = ctypes.c_void_p()
        if self.dll.PdhOpenQueryW(None, None, ctypes.byref(self.q)) != 0:
            raise OSError("PdhOpenQuery")

    def add(self, path):
        h = ctypes.c_void_p()
        if self.dll.PdhAddEnglishCounterW(self.q, ctypes.c_wchar_p(path), None, ctypes.byref(h)) != 0:
            return None
        return h

    def collect(self):
        return self.dll.PdhCollectQueryData(self.q) == 0

    def values(self, h):
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        r = self.dll.PdhGetFormattedCounterArrayW(h, self.FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), None)
        if r != self.MORE_DATA or not size.value:
            return {}
        buf = (ctypes.c_byte * size.value)()
        r = self.dll.PdhGetFormattedCounterArrayW(h, self.FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), buf)
        if r != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_PDH_ITEM))
        out = {}
        for i in range(count.value):
            it = items[i]
            if it.FmtValue.CStatus in (0, 1) and it.szName:
                out[it.szName] = out.get(it.szName, 0.0) + it.FmtValue.doubleValue
        return out


class EnergyMeter:
    """واط المعالج من «Energy Meter» المدمج بويندوز 10/11 (RAPL) — بدون أي برنامج إضافي."""

    def __init__(self):
        self.ok = False
        if not IS_WIN:
            return
        try:
            self.pdh = Pdh()
            self.h = self.pdh.add(r"\Energy Meter(*)\Power")
            self.ok = self.h is not None and self.pdh.collect()
        except Exception:
            self.ok = False

    def cpu_watts(self):
        if not self.ok:
            return None
        try:
            self.pdh.collect()
            vals = self.pdh.values(self.h)
        except Exception:
            return None
        pkg = [v for k, v in vals.items() if k.lower().endswith("pkg")]
        if not pkg:
            return None
        w = sum(pkg) / 1000.0          # mW -> W
        return w if 0 < w < 400 else None


class GpuPerProcess:
    """نسبة استخدام كرت الشاشة لكل برنامج من عدّادات ويندوز (إذا متوفرة)."""

    def __init__(self):
        self.ok = False
        if not IS_WIN:
            return
        try:
            self.pdh = Pdh()
            self.h = self.pdh.add(r"\GPU Engine(*)\Utilization Percentage")
            self.ok = self.h is not None and self.pdh.collect()
        except Exception:
            self.ok = False

    def read(self):
        if not self.ok:
            return {}
        out = {}
        try:
            self.pdh.collect()
            for inst, val in self.pdh.values(self.h).items():
                if val > 0 and "pid_" in inst:
                    try:
                        pid = int(inst.split("pid_")[1].split("_")[0])
                    except ValueError:
                        continue
                    out[pid] = out.get(pid, 0.0) + val
        except Exception:
            pass
        return out


# ---------- العمليات (البرامج الشغّالة)
def win_processes():
    """{pid: (ثواني المعالج, الاسم)} لكل البرامج — من NtQuerySystemInformation."""
    ntdll = ctypes.windll.ntdll
    size = 1 << 20
    for _ in range(6):
        buf = ctypes.create_string_buffer(size)
        need = wintypes.ULONG(0)
        st = ntdll.NtQuerySystemInformation(5, buf, size, ctypes.byref(need)) & 0xFFFFFFFF
        if st == 0:
            break
        if st == 0xC0000004:            # البفر صغير
            size = max(size * 2, need.value + 65536)
            continue
        return {}
    else:
        return {}
    raw = buf.raw
    base = ctypes.addressof(buf)
    out, off = {}, 0
    while True:
        nxt = struct.unpack_from("<I", raw, off)[0]
        user, kern = struct.unpack_from("<qq", raw, off + 40)
        ln = struct.unpack_from("<H", raw, off + 56)[0]
        ptr = struct.unpack_from("<Q", raw, off + 64)[0]
        pid = struct.unpack_from("<Q", raw, off + 80)[0]
        if pid and ln and base <= ptr < base + size:
            o = ptr - base
            out[pid] = ((user + kern) / 1e7, raw[o:o + ln].decode("utf-16-le", "replace"))
        if nxt == 0:
            break
        off += nxt
    return out


def exe_path(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        n = wintypes.DWORD(1024)
        b = ctypes.create_unicode_buffer(1024)
        if k.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n)):
            return b.value
    finally:
        k.CloseHandle(h)
    return ""


def file_description(path):
    """اسم البرنامج الحلو (FileDescription) من معلومات الملف."""
    try:
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        data = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, data):
            return ""
        p, n = ctypes.c_void_p(), wintypes.UINT(0)
        langs = []
        if ver.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(n)) and n.value >= 4:
            arr = ctypes.cast(p, ctypes.POINTER(wintypes.WORD))
            langs = [(arr[i], arr[i + 1]) for i in range(0, n.value // 2, 2)]
        for lang, cp in langs + [(0x0409, 0x04B0), (0x0409, 0x04E4)]:
            key = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\FileDescription"
            if ver.VerQueryValueW(data, key, ctypes.byref(p), ctypes.byref(n)) and n.value > 1:
                s = ctypes.wstring_at(p, n.value - 1).strip()
                if s:
                    return s
    except Exception:
        pass
    return ""


def run_hidden(args, timeout=20):
    import subprocess
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, (r.stdout or "").strip()
    except Exception:
        return 1, ""


def powershell(cmd):
    return run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd])


# ---------------------------------------------------------------- البطارية والشاحن
class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def on_ac_power():
    try:
        s = SYSTEM_POWER_STATUS()
        ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))
        return s.ACLineStatus == 1, s.BatteryLifePercent
    except Exception:
        return True, 255


class BatteryReader:
    """معدّل الشحن والتفريغ (واط) من ويندوز مباشرة."""

    def rates(self):
        if not IS_WIN:
            return 0.0, 0.0
        try:
            return native_battery_rates()
        except Exception:
            return 0.0, 0.0


# ---------------------------------------------------------------- الحساسات
def parse_watts(value):
    if not isinstance(value, str) or not value.strip().endswith("W"):
        return None
    try:
        return abs(float(value.replace("W", "").replace(",", ".").strip()))
    except ValueError:
        return None


def classify(hw):
    text = (hw.get("Text") or "").lower()
    img = (hw.get("ImageURL") or "").lower()
    if "cpu" in img or any(k in text for k in ("ryzen", "core i", "core ultra", "xeon", "intel core", "athlon")):
        return "cpu"
    # كرت الشاشة المدمج (Intel / AMD Radeon Graphics) واطه محسوب أصلاً جوّا CPU Package،
    # فمنعدّ بس الكروت المنفصلة عشان ما نحسب مرتين.
    if "nvidia" in img or any(k in text for k in ("geforce", "rtx", "gtx", "nvidia", "radeon rx")):
        return "gpu"
    return None


def collect_power(node, out):
    for ch in node.get("Children", []) or []:
        w = parse_watts(ch.get("Value"))
        if w is not None:
            out.append(((ch.get("Text") or "").lower(), w))
        collect_power(ch, out)


def pick(sensors, keys):
    for key in keys:
        for name, w in sensors:
            if key in name:
                return w
    return None


def read_lhm(url):
    with urllib.request.urlopen(url, timeout=2) as r:
        root = json.loads(r.read().decode("utf-8"))
    cpu = gpu = 0.0
    found = False
    for comp in root.get("Children", []):
        for hw in comp.get("Children", []):
            kind = classify(hw)
            if not kind:
                continue
            sensors = []
            collect_power(hw, sensors)
            w = pick(sensors, CPU_KEYS if kind == "cpu" else GPU_KEYS)
            if w is None:
                continue
            found = True
            if kind == "cpu":
                cpu += w
            else:
                gpu += w
    if not found:
        raise RuntimeError("لم يُعثر على حساسات للطاقة")
    return cpu, gpu


def read_fallback(cfg):
    return cfg["fallback_cpu_watts"] * (0.12 + 0.88 * cpu_load()), 0.0


# ---------------------------------------------------------------- التخزين
def empty_day():
    return {"wh": 0.0, "seconds": 0.0, "hours": {}}


def load_data():
    raw = load_json(DATA_PATH, {})
    if "days" not in raw:  # تحويل ملف النسخة القديمة {"تاريخ": واط_ساعة}
        raw = {"days": {k: {"wh": v, "seconds": 0.0, "hours": {}}
                        for k, v in raw.items() if isinstance(v, (int, float))},
               "sessions": []}
    raw.setdefault("sessions", [])
    return raw


# ---------------------------------------------------------------- العدّاد
class Meter:
    def __init__(self, cfg, battery_factory=BatteryReader, ac_func=on_ac_power, lhm_func=read_lhm):
        self.cfg = cfg
        self.data = load_data()
        calib = load_json(CALIB_PATH, {})
        self.other = float(calib.get("other_parts_watts", cfg["other_parts_watts"]))
        self.calib_samples = int(calib.get("samples", 0))
        self.battery_factory, self.ac_func, self.lhm_func = battery_factory, ac_func, lhm_func
        self.lock = threading.Lock()
        self.cpu = self.gpu = self.device = self.wall = self.charge = 0.0
        self.peak = 0.0
        self.ac, self.percent = True, 255
        self.source = "..."
        self.lhm_ok = False
        self._last = None
        self._last_save = time.time()
        self.battery = None
        self.energy = None
        self.source_kind = "est"
        # «منذ أول تشغيل» ما بيرجع للصفر: محفوظ بملف بـ Documents\PowerMeter
        self.session_file = session_path()
        saved = load_json(self.session_file, {})
        if all(k in saved for k in ("start", "wh", "seconds")):
            self.session = {"start": saved["start"], "wh": float(saved["wh"]), "seconds": float(saved["seconds"])}
        else:
            self.new_session()

    # ---------- الجلسة (منذ أول تشغيل البرنامج أو من آخر ريستارت)
    def new_session(self):
        self.session = {"start": datetime.now().isoformat(timespec="seconds"), "wh": 0.0, "seconds": 0.0}

    def archive_session(self):
        """بيحفظ الجلسة الحالية بالإحصائيات (لازم يكون الـ lock مسكّر)."""
        s = dict(self.session)
        s["end"] = datetime.now().isoformat(timespec="seconds")
        if s["seconds"] >= 5:
            self.data["sessions"].append(s)
            self.data["sessions"] = self.data["sessions"][-500:]

    def reset_session(self):
        with self.lock:
            self.archive_session()
            self.new_session()
            self.save()

    # ---------- القياس
    def sample(self):
        cfg = self.cfg
        if self.battery is None:
            self.battery = self.battery_factory()
        ac, percent = self.ac_func()
        charge, discharge = self.battery.rates()

        try:
            cpu, gpu = self.lhm_func(cfg["lhm_url"])
            lhm_ok, kind = True, "lhm"
        except Exception:
            if self.energy is None:
                self.energy = EnergyMeter()
            em = self.energy.cpu_watts()
            if em is not None:
                cpu, gpu = em, 0.0
                lhm_ok, kind = True, "em"
            else:
                cpu, gpu = read_fallback(cfg)
                lhm_ok, kind = False, "est"
        self.source_kind = kind

        if not ac and discharge > 0:
            device = discharge
            wall = 0.0  # بينحسب بعدين وقت الشحن
            if lhm_ok:
                measured_other = min(max(discharge - cpu - gpu, 1.0), 60.0)
                self.other += 0.02 * (measured_other - self.other)
                self.calib_samples += 1
            source = "على البطارية • قياس حقيقي"
        else:
            device = cpu + gpu + self.other
            in_battery = charge if (ac and cfg.get("count_battery_charging", True)) else 0.0
            wall = (device + in_battery) / max(cfg["charger_efficiency"], 0.5)
            if lhm_ok:
                source = ("على الشاحن • قياس ويندوز للمعالج" if kind == "em" else "على الشاحن • قياس حساسات") + (
                    " • معايرة جاهزة" if self.calib_samples > 150 else
                    " • شغّل الجهاز على البطارية قليلاً لمعايرته")
            else:
                source = "تقدير تقريبي • جهازك لا يوفّر قياساً للمعالج"
        wall += cfg["external_monitor_watts"]

        now = time.time()
        with self.lock:
            if self._last is not None:
                dt = now - self._last
                # ما منحسب فترات النوم (Sleep)، ولا إشي وانت على البطارية (الكهرباء مقطوعة)
                if dt <= cfg["sample_seconds"] * 5 and ac:
                    self._add(datetime.now(), wall * dt / 3600.0, dt)
            self._last = now
            self.cpu, self.gpu, self.device, self.wall = cpu, gpu, device, wall
            self.charge, self.ac, self.percent = (charge if ac else 0.0), ac, percent
            self.source, self.lhm_ok = source, lhm_ok
            self.peak = max(self.peak, wall, device)
            if now - self._last_save > 30:
                self.save()

    def _add(self, when, wh, dt):
        day = self.data["days"].setdefault(when.date().isoformat(), empty_day())
        day["wh"] += wh
        day["seconds"] += dt
        h = str(when.hour)
        hour = day["hours"].setdefault(h, {"wh": 0.0, "seconds": 0.0})
        hour["wh"] += wh
        hour["seconds"] += dt
        self.session["wh"] += wh
        self.session["seconds"] += dt

    def save(self):
        save_json(DATA_PATH, self.data)
        try:
            save_json(self.session_file, dict(self.session, saved=datetime.now().isoformat(timespec="seconds")))
        except Exception:
            pass
        save_json(CALIB_PATH, {"other_parts_watts": round(self.other, 2), "samples": self.calib_samples})
        self._last_save = time.time()

    def close(self):
        with self.lock:
            self.save()          # الجلسة بتضل محفوظة وبتكمّل المرة الجاية

    # ---------- أرقام للعرض
    def day(self, key=None):
        return self.data["days"].get(key or date.today().isoformat(), empty_day())

    def month_kwh(self):
        prefix = date.today().strftime("%Y-%m")
        return sum(d["wh"] for k, d in self.data["days"].items() if k.startswith(prefix)) / 1000.0

    def month_seconds(self):
        prefix = date.today().strftime("%Y-%m")
        return sum(d["seconds"] for k, d in self.data["days"].items() if k.startswith(prefix))

    def add_apps(self, apps, dt):
        with self.lock:
            day = self.data["days"].setdefault(date.today().isoformat(), empty_day())
            store = day.setdefault("apps", {})
            for name, w in apps.items():
                if w > 0:
                    store[name] = store.get(name, 0.0) + w * dt / 3600.0

    def cost_watts(self):
        """الواط اللي عم تدفع حقه هلّأ: على البطارية صفر (الكهرباء مقطوعة)."""
        return self.wall if self.ac else 0.0

    def month_forecast_wh(self):
        """معدّل اليوم من أول ما بلّش التسجيل هذا الشهر × عدد أيام الشهر."""
        now = datetime.now()
        month_start = datetime(now.year, now.month, 1)
        nxt = datetime(now.year + (now.month == 12), now.month % 12 + 1, 1)
        prefix = now.strftime("%Y-%m")
        recorded = sorted(k for k in self.data["days"] if k.startswith(prefix))
        start = max(month_start, datetime.fromisoformat(recorded[0])) if recorded else month_start
        elapsed = max((now - start).total_seconds() / 86400.0, 0.5)
        return self.month_kwh() * 1000.0 / elapsed * (nxt - month_start).days

    def typical_watts(self):
        """معدّل الواط بآخر 7 أيام (للتنبيه لما الاستهلاك يعلى)."""
        keys = sorted(self.data["days"])[-8:-1]
        vals = [self.data["days"][k]["wh"] / (self.data["days"][k]["seconds"] / 3600.0)
                for k in keys if self.data["days"][k]["seconds"] > 3600]
        return sum(vals) / len(vals) if vals else 0.0

    def run_forever(self):
        cpu_load()
        while True:
            try:
                self.sample()
            except Exception as e:
                self.source = f"خطأ: {e}"
            time.sleep(self.cfg["sample_seconds"])


# ---------------------------------------------------------------- التشغيل مع الويندوز
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "PowerMeter"


def startup_command():
    launcher = os.environ.get("POWERMETER_EXE")   # بيحطه PowerMeter.exe لما يشغّل البرنامج
    if launcher and os.path.exists(launcher):
        return f'"{launcher}" --minimized'
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pyw if os.path.exists(pyw) else sys.executable}" "{os.path.abspath(__file__)}" --minimized'


def autostart_value():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, APP_NAME)[0]
    except Exception:
        return None


def autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
        return True
    except Exception:
        return False


def set_autostart(on):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, startup_command())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False



# ---------------------------------------------------------------- الكتابة العربية
# ويندوز بيرتّب العربي لحاله. أنظمة ثانية (أو بعض نسخ Tk) بترسمه مقلوب وحروفه مفصولة،
# فمنرتّبه نحنا بـ arabic_reshaper + python-bidi.
# من config.json:  "arabic_fix": "auto" (افتراضي)  أو  "on"  أو  "off"
_AR_ON = False


def _has_arabic(t):
    return any("\u0600" <= ch <= "\u06FF" for ch in t)


_LATIN_DIGITS = False
NODS = "\u206f"     # Nominal Digit Shapes: بيقول لويندوز «خلّي الأرقام إنجليزي» بدون ما يغيّر الترتيب


def ar(t):
    if not isinstance(t, str):
        return t
    if _AR_ON and _has_arabic(t):
        return "\n".join(_ar_line(line) for line in t.split("\n"))
    if _LATIN_DIGITS and any(ch.isdigit() for ch in t) and not t.startswith(NODS):
        return "\n".join(NODS + line for line in t.split("\n"))
    return t


def _ar_line(line):
    import arabic_reshaper
    from bidi.algorithm import get_display
    return get_display(arabic_reshaper.reshape(line), base_dir="R")


def _wrap_kw(kw):
    if "text" in kw:
        kw["text"] = ar(kw["text"])
    if "values" in kw and isinstance(kw["values"], (list, tuple)):
        kw["values"] = tuple(ar(v) for v in kw["values"])
    return kw


def install_arabic_fix(mode, latin_digits=True):
    """بيصلّح كل النصوص بالواجهة من مكان واحد (ترتيب العربي، والأرقام الإنجليزية على ويندوز)."""
    global _AR_ON, _LATIN_DIGITS
    _LATIN_DIGITS = bool(latin_digits) and sys.platform.startswith("win")
    mode = str(mode).lower()
    if mode == "auto":
        on = not sys.platform.startswith("win")
    else:
        on = mode in ("on", "true", "1", "yes")
    if on:
        try:
            import arabic_reshaper  # noqa: F401
            from bidi.algorithm import get_display  # noqa: F401
        except ImportError:
            on = False
    _AR_ON = on
    if not on and not _LATIN_DIGITS:
        return

    def patch_widget(cls):
        orig_init, orig_conf = cls.__init__, cls.configure

        def __init__(self, master=None, cnf={}, **kw):
            orig_init(self, master, _wrap_kw(dict(cnf)) if cnf else cnf, **_wrap_kw(kw))

        def configure(self, cnf=None, **kw):
            return orig_conf(self, _wrap_kw(dict(cnf)) if isinstance(cnf, dict) else cnf, **_wrap_kw(kw))

        cls.__init__, cls.configure, cls.config = __init__, configure, configure

    for cls in (tk.Label, tk.Checkbutton, tk.Button):
        patch_widget(cls)

    o_ct, o_ic = tk.Canvas.create_text, tk.Canvas.itemconfigure
    tk.Canvas.create_text = lambda self, *a, **kw: o_ct(self, *a, **_wrap_kw(kw))

    def itemconfigure(self, tag, cnf=None, **kw):
        return o_ic(self, tag, cnf, **_wrap_kw(kw))
    tk.Canvas.itemconfigure = tk.Canvas.itemconfig = itemconfigure

    o_h, o_ins, o_add = ttk.Treeview.heading, ttk.Treeview.insert, ttk.Notebook.add
    ttk.Treeview.heading = lambda self, column, option=None, **kw: o_h(self, column, option, **_wrap_kw(kw))
    ttk.Treeview.insert = lambda self, parent, index, iid=None, **kw: o_ins(self, parent, index, iid, **_wrap_kw(kw))
    ttk.Notebook.add = lambda self, child, **kw: o_add(self, child, **_wrap_kw(kw))

    for name in ("askyesno", "showwarning", "showinfo"):
        orig = getattr(messagebox, name)

        def wrapped(title=None, message=None, _o=orig, **kw):
            return _o(title, ar(message), **kw)
        setattr(messagebox, name, wrapped)

# ---------------------------------------------------------------- الواجهة
BG = "#0d1110"
CARD = "#151c1a"
CARD2 = "#1b2421"
TRACK = "#1e2a26"
GREEN = "#30D158"
GREEN_DIM = "#1f6b45"
GREEN_GLOW = "#173d2b"
FG = "#e9f1ed"
DIM = "#7f8f88"
FONT = "IBM Plex Sans Arabic"
FALLBACK_FONT = "Segoe UI"
UI_SCALE = 1.0          # بيتحدد حسب دقة الشاشة (2K/4K) أول ما تنفتح النافذة


def S(v):
    """حوّل أبعاد بالبكسل لحجمها الصحيح حسب دقة الشاشة."""
    return int(round(v * UI_SCALE))


def enable_sharp_display():
    """ويندوز بيكبّر البرامج القديمة بالبكسلات فبتطلع مغبّشة. هيك منرسم بدقة الشاشة الحقيقية."""
    if not IS_WIN:
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # Per-Monitor V2
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def detect_scale(root):
    global UI_SCALE
    try:
        UI_SCALE = max(1.0, min(root.winfo_fpixels("1i") / 96.0, 3.0))
    except Exception:
        UI_SCALE = 1.0


def font_dir():
    base = getattr(sys, "_MEIPASS", APP_DIR)   # جوّا ملف الـ exe أو جنب السكربت
    return os.path.join(base, "fonts")


def load_fonts():
    """بيحمّل خط IBM Plex Sans Arabic من مجلد fonts بدون ما يحتاج تثبيت (قبل ما تنفتح النافذة)."""
    d = font_dir()
    if not os.path.isdir(d):
        return
    files = []
    for sub in (d, os.path.join(d, "pdf")):      # pdf فيه Medium و SemiBold كمان
        if os.path.isdir(sub):
            files += [os.path.join(sub, n) for n in os.listdir(sub) if n.lower().endswith(".ttf")]
    if sys.platform.startswith("win"):
        FR_PRIVATE = 0x10   # الخط بيكون للبرنامج بس، وما بيتثبّت على الجهاز
        for p in files:
            try:
                ctypes.windll.gdi32.AddFontResourceExW(p, FR_PRIVATE, 0)
            except Exception:
                pass
    else:
        import shutil
        target = os.path.expanduser("~/.local/share/fonts")
        try:
            os.makedirs(target, exist_ok=True)
            for p in files:
                dst = os.path.join(target, os.path.basename(p))
                if not os.path.exists(dst):
                    shutil.copy(p, dst)
        except Exception:
            pass


def set_app_icon(root):
    base = getattr(sys, "_MEIPASS", APP_DIR)
    ico, png = os.path.join(base, "icon.ico"), os.path.join(base, "icon.png")
    try:
        if sys.platform.startswith("win") and os.path.exists(ico):
            root.iconbitmap(default=ico)
        elif os.path.exists(png):
            root.iconphoto(True, tk.PhotoImage(file=png))
    except Exception:
        pass


def pick_font(root):
    """إذا الخط ما انحمّل لأي سبب، منرجع لخط الويندوز العادي."""
    global FONT
    from tkinter import font as tkfont
    if FONT not in tkfont.families(root):
        FONT = FALLBACK_FONT


def fmt_hours(seconds):
    h, m = divmod(int(seconds // 60), 60)
    return f"{h}:{m:02d}"


def nice_max(v):
    for step in (40, 60, 80, 100, 120, 150, 200, 250, 300, 400, 500):
        if v * 1.15 <= step:
            return step
    return int(v * 1.2 / 100 + 1) * 100



BORDER = "#24302c"
YELLOW = "#f5c84b"
CYAN = "#3cc7d6"
RED = "#ff6b6b"
SYM = "₪"
_NUM_RUN = None
CURRENCIES = [  # (الرمز المختصر، الرمز، عربي، إنجليزي)
    ("ILS", "₪", "شيكل", "Israeli shekel"),
    ("USD", "$", "دولار أمريكي", "US dollar"),
    ("EUR", "€", "يورو", "Euro"),
    ("GBP", "£", "جنيه إسترليني", "British pound"),
    ("JOD", "JD", "دينار أردني", "Jordanian dinar"),
    ("EGP", "EGP", "جنيه مصري", "Egyptian pound"),
    ("SAR", "SAR", "ريال سعودي", "Saudi riyal"),
    ("AED", "AED", "درهم إماراتي", "UAE dirham"),
    ("KWD", "KWD", "دينار كويتي", "Kuwaiti dinar"),
    ("QAR", "QAR", "ريال قطري", "Qatari riyal"),
    ("TRY", "₺", "ليرة تركية", "Turkish lira"),
]


def set_currency(code):
    """بيغيّر رمز العملة بكل البرنامج والتقارير."""
    global SYM, _NUM_RUN
    for c, sym, *_ in CURRENCIES:
        if c == code:
            SYM = sym
            break
    else:
        SYM = "\u20aa"
    _NUM_RUN = None


def hour12(h, full=False):
    """الساعة بنظام 12 ساعة: 14 → 2pm (أو 2:00 PM لما full)."""
    h = int(h) % 24
    n = h % 12 or 12
    ap = "am" if h < 12 else "pm"
    return f"{n}:00 {ap.upper()}" if full else f"{n}{ap}"


def money(v):
    if v >= 100:
        return f"{v:,.0f} {SYM}"
    if v >= 1:
        return f"{v:,.2f} {SYM}"
    return f"{v:.3f} {SYM}"


# ---------------------------------------------------------------- استهلاك البرامج
class AppTracker:
    """بيوزّع واط المعالج وكرت الشاشة على البرامج (تقريبي).
    المعالج بيصرف كهربا حتى وهو مرتاح (الاستهلاك الأساسي)، فمنوزّع بس الزيادة فوق هالأساسي
    حسب شو كل برنامج استعمل من المعالج، والأساسي بينعرض لحاله."""
    SKIP = {"system idle process", "idle", "memory compression", "registry", "secure system"}
    NAMES = {
        "system": "نواة ويندوز", "dwm.exe": "مدير نوافذ سطح المكتب", "csrss.exe": "عمليات ويندوز الأساسية",
        "svchost.exe": "خدمات ويندوز", "explorer.exe": "مستكشف الملفات", "pythonw.exe": "PowerMeter",
        "audiodg.exe": "خدمة الصوت في ويندوز", "msmpeng.exe": "حماية ويندوز (Defender)", "searchhost.exe": "بحث ويندوز",
        "lsass.exe": "أمان ويندوز", "wmiprvse.exe": "خدمة WMI", "taskmgr.exe": "مدير المهام",
        "searchindexer.exe": "فهرسة ملفات ويندوز", "system interrupts": "مقاطعات النظام",
    }
    IDLE_WINDOW = 15 * 60          # منلاقي «المرتاح» كأقل قراءة بآخر ربع ساعة

    def __init__(self, meter):
        self.meter = meter
        self.prev = {}
        self.names = {}
        self.now = []
        self.idle_w = 0.0
        self._cpu_hist = []
        self.gpu = None
        self._last = None

    def friendly(self, name, pid):
        if name in self.names:
            return self.names[name]
        if name.lower() in self.NAMES:
            self.names[name] = self.NAMES[name.lower()]
            return self.names[name]
        nice = name[:-4] if name.lower().endswith(".exe") else name
        if IS_WIN:
            path = exe_path(pid)
            desc = file_description(path) if path else ""
            if desc:
                nice = desc
        self.names[name] = nice
        return nice

    def snapshot(self):
        """{pid: (ثواني المعالج, الاسم)}"""
        if IS_WIN:
            return win_processes()
        if psutil is None:
            return {}
        out = {}
        for p in psutil.process_iter(["pid", "name", "cpu_times"]):
            info = p.info
            if info.get("pid") and info.get("cpu_times") is not None:
                ct = info["cpu_times"]
                out[info["pid"]] = (ct.user + ct.system, info.get("name") or "?")
        return out

    def step(self):
        if self.gpu is None:
            self.gpu = GpuPerProcess()
        cur, deltas, busy = {}, {}, 0.0
        for pid, (t, name) in self.snapshot().items():
            if name.lower() in self.SKIP:
                continue
            cur[pid] = (t, name, pid)
        for pid, (t, name, exe) in cur.items():
            old = self.prev.get(pid)
            if old and old[1] == name:
                d = max(0.0, t - old[0])
                if d > 0:
                    deltas[pid] = d
                    busy += d
        self.prev = cur
        gpu_util = self.gpu.read()

        m = self.meter
        with m.lock:
            cpu_w, gpu_w = m.cpu, m.gpu
        now_t = time.time()
        if cpu_w > 0:
            self._cpu_hist.append((now_t, cpu_w))
        self._cpu_hist = [(t, w) for t, w in self._cpu_hist if now_t - t <= self.IDLE_WINDOW]
        if len(self._cpu_hist) >= 24:          # أول دقيقتين: منفترض الثلث أساسي
            idle = min(w for _, w in self._cpu_hist)
        else:
            idle = cpu_w * 0.35
        self.idle_w = min(idle, cpu_w)
        dyn_w = max(cpu_w - self.idle_w, 0.0)
        apps = {}
        for pid, d in deltas.items():
            n = self.friendly(cur[pid][1], pid)
            apps[n] = apps.get(n, 0.0) + dyn_w * d / busy
        if gpu_w > 0:
            gsum = sum(u for pid, u in gpu_util.items() if pid in cur)
            if gsum > 0:
                for pid, u in gpu_util.items():
                    if pid in cur:
                        n = self.friendly(cur[pid][1], pid)
                        apps[n] = apps.get(n, 0.0) + gpu_w * u / gsum
            elif busy > 0:
                for pid, d in deltas.items():
                    n = self.friendly(cur[pid][1], pid)
                    apps[n] = apps.get(n, 0.0) + gpu_w * d / busy

        now = time.time()
        if self._last is not None and now - self._last < 30:
            if m.ac:                       # على البطارية ما منحسب
                m.add_apps(apps, now - self._last)
        self._last = now
        self.now = sorted(apps.items(), key=lambda kv: -kv[1])

    def run_forever(self):
        while True:
            try:
                self.step()
            except Exception:
                pass
            time.sleep(self.meter.cfg.get("app_sample_seconds", 5))


# ---------------------------------------------------------------- وضع التوفير
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    import uuid
    u = uuid.UUID(text)
    g = _GUID()
    g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
    for i, b in enumerate(u.bytes[8:]):
        g.Data4[i] = b
    return g


def _guid_str(g):
    import uuid
    return str(uuid.UUID(bytes=g.Data1.to_bytes(4, "big") + g.Data2.to_bytes(2, "big") +
                         g.Data3.to_bytes(2, "big") + bytes(g.Data4)))


EFFICIENCY_OVERLAY = "961cc777-2547-4f9d-8174-7d86181b8a7a"   # «أفضل كفاءة للطاقة» بويندوز 10/11
BALANCED_OVERLAY = "00000000-0000-0000-0000-000000000000"
POWER_SAVER_PLAN = "a1841308-3541-4fab-bc81-f71556f20b4a"
BALANCED_PLAN = "381b4222-f694-41f0-9685-ff5bb260df2e"


class Saver:
    def __init__(self):
        self.prev_overlay = None
        self.prev_brightness = None
        self.used_plan = False

    def efficiency_on(self):
        try:
            return self._overlay() == EFFICIENCY_OVERLAY or self.used_plan
        except Exception:
            return self.used_plan

    def _overlay(self):
        g = _GUID()
        ctypes.windll.powrprof.PowerGetEffectiveOverlayScheme(ctypes.byref(g))
        return _guid_str(g)

    def set_efficiency(self, on):
        if not IS_WIN:
            return False
        try:
            if on:
                try:
                    self.prev_overlay = self._overlay()
                except Exception:
                    self.prev_overlay = BALANCED_OVERLAY
                if self.prev_overlay == EFFICIENCY_OVERLAY:
                    self.prev_overlay = BALANCED_OVERLAY
                r = ctypes.windll.powrprof.PowerSetActiveOverlayScheme(ctypes.byref(_guid(EFFICIENCY_OVERLAY)))
                if r == 0:
                    return True
            else:
                if self.used_plan:
                    self._powercfg(BALANCED_PLAN)
                    self.used_plan = False
                    return True
                r = ctypes.windll.powrprof.PowerSetActiveOverlayScheme(
                    ctypes.byref(_guid(self.prev_overlay or BALANCED_OVERLAY)))
                if r == 0:
                    return True
        except Exception:
            pass
        if on and self._powercfg(POWER_SAVER_PLAN):   # أجهزة قديمة: خطة توفير الطاقة
            self.used_plan = True
            return True
        return False

    @staticmethod
    def _powercfg(guid):
        return run_hidden(["powercfg", "/setactive", guid])[0] == 0

    def set_brightness(self, level=None):
        """level=None يعني رجّع الإضاءة زي ما كانت."""
        if not IS_WIN:
            return False
        if level is not None and self.prev_brightness is None:
            code, out = powershell("(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness "
                                   "| Select-Object -First 1).CurrentBrightness")
            try:
                self.prev_brightness = int(out.splitlines()[-1])
            except (ValueError, IndexError):
                self.prev_brightness = 70
        target = int(level if level is not None else (self.prev_brightness or 70))
        code, _ = powershell("Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods | "
                             "Invoke-CimMethod -MethodName WmiSetBrightness "
                             f"-Arguments @{{Timeout=[uint32]0; Brightness=[byte]{target}}} | Out-Null")
        if level is None:
            self.prev_brightness = None
        return code == 0


# ---------------------------------------------------------------- تصدير لإكسل
def export_excel(meter, path):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    with meter.lock:
        data = json.loads(json.dumps(meter.data))
    price = meter.cfg["price_per_kwh"]
    days = data["days"]
    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F6B45")

    def sheet(title, headers, rows, formats, widths):
        ws = wb.create_sheet(title)
        ws.sheet_view.rightToLeft = True
        ws.append(headers)
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(horizontal="center")
        for r in rows:
            ws.append(list(r))
        for i, (fmt, w) in enumerate(zip(formats, widths), 1):
            ws.column_dimensions[get_column_letter(i)].width = w
            if fmt:
                for row in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                    row[0].number_format = fmt
        ws.freeze_panes = "A2"
        return ws

    months = {}
    for k, d in days.items():
        mth = months.setdefault(k[:7], [0.0, 0.0, 0])
        mth[0] += d["wh"]
        mth[1] += d["seconds"]
        mth[2] += 1
    ws = sheet("الأشهر", ["الشهر", "الاستهلاك kWh", f"التكلفة ({SYM})", "ساعات التشغيل", "عدد الأيام", "معدّل اليوم kWh"],
               [(k, v[0] / 1000, v[0] / 1000 * price, v[1] / 3600, v[2], v[0] / 1000 / max(v[2], 1))
                for k, v in sorted(months.items())],
               [None, "0.000", "#,##0.00", "0.0", "0", "0.000"], [12, 16, 14, 16, 12, 16])
    n = len(months) + 1
    if n > 1:
        ws.append(["المجموع", f"=SUM(B2:B{n})", f"=SUM(C2:C{n})", f"=SUM(D2:D{n})", f"=SUM(E2:E{n})", ""])
        for c in ws[n + 1]:
            c.font = Font(bold=True)
        ws[f"B{n + 1}"].number_format, ws[f"C{n + 1}"].number_format, ws[f"D{n + 1}"].number_format = "0.000", "#,##0.00", "0.0"

    sheet("الأيام", ["التاريخ", "الاستهلاك kWh", f"التكلفة ({SYM})", "ساعات التشغيل", "متوسط واط"],
          [(k, d["wh"] / 1000, d["wh"] / 1000 * price, d["seconds"] / 3600,
            d["wh"] / (d["seconds"] / 3600) if d["seconds"] > 60 else 0) for k, d in sorted(days.items())],
          [None, "0.000", "#,##0.00", "0.0", "0.0"], [12, 16, 14, 16, 12])

    hrows = []
    for k in sorted(days):
        for h in sorted(days[k].get("hours", {}), key=int):
            v = days[k]["hours"][h]
            hrows.append((k, hour12(h, True), v["wh"], v["seconds"] / 60, v["wh"] / 1000 * price))
    sheet("الساعات", ["التاريخ", "الساعة", "الاستهلاك Wh", "دقائق التشغيل", f"التكلفة ({SYM})"],
          hrows, [None, None, "0.0", "0", "#,##0.000"], [12, 10, 14, 14, 14])

    arows = []
    for k in sorted(days):
        for name, wh in sorted(days[k].get("apps", {}).items(), key=lambda kv: -kv[1]):
            if wh >= 0.05:
                arows.append((k, name, wh, wh / 1000 * price))
    sheet("البرامج", ["التاريخ", "البرنامج", "الاستهلاك Wh (تقريبي)", f"التكلفة ({SYM})"],
          arows, [None, None, "0.0", "#,##0.000"], [12, 34, 20, 14])

    sheet("الجلسات", ["البداية", "النهاية", "المدة (ساعة)", "الاستهلاك kWh", f"التكلفة ({SYM})"],
          [(s["start"].replace("T", " "), s["end"].replace("T", " "), s["seconds"] / 3600, s["wh"] / 1000,
            s["wh"] / 1000 * price) for s in data["sessions"]],
          [None, None, "0.0", "0.000", "#,##0.00"], [20, 20, 14, 16, 14])

    del wb["Sheet"]
    wb.save(path)


# ---------------------------------------------------------------- تقرير PDF
AR_MONTHS = ["كانون الثاني", "شباط", "آذار", "نيسان", "أيار", "حزيران",
             "تموز", "آب", "أيلول", "تشرين الأول", "تشرين الثاني", "كانون الأول"]

# سلّم الخطوط بالتقرير: (الوزن، الحجم بالنقطة)
PDF_TYPE = {
    "title": ("Bold", 22),      # عنوان التقرير
    "subtitle": ("Regular", 11),
    "section": ("SemiBold", 13),  # عناوين الأقسام
    "kpi_value": ("Bold", 17),  # أرقام البطاقات
    "kpi_label": ("Medium", 8.5),
    "name": ("Medium", 12),      # الاسم تحت العنوان
    "bar_value": ("Medium", 6.5),
    "kpi_note": ("Regular", 7.5),
    "th": ("SemiBold", 9),      # رأس الجدول
    "td": ("Regular", 9),       # صفوف الجدول
    "td_strong": ("SemiBold", 9),
    "axis": ("Regular", 7),
    "note": ("Regular", 7.5),   # الملاحظات والتذييل
}
PDF_COLORS = {
    "ink": "#17201c", "muted": "#66736d", "line": "#e2e8e5", "soft": "#f3f7f5",
    "green": "#1f9d5c", "green_soft": "#e6f5ed", "green_dark": "#14733f",
}


def _pdf_ar(t):
    """العربي بالـ PDF لازم ينوصل وينرتّب من اليمين لليسار."""
    t = str(t)
    if not _has_arabic(t):
        return t
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(t), base_dir="R")
    except Exception:
        return t


def _period_days(days, period, ref=None):
    today = ref or date.today()
    if period == "today":
        keys = [today.isoformat()]
    elif period == "month":
        pre = today.strftime("%Y-%m")
        keys = [k for k in days if k.startswith(pre) and k <= today.isoformat()]
    else:
        keys = [k for k in days if k <= today.isoformat()]
    return sorted(k for k in keys if k in days)


def export_pdf(meter, path, period, name=None, charts=None, day=None):
    """period: today / month / all.  day: تاريخ يوم معيّن (للتقارير اليومية التلقائية)."""
    try:
        import PIL  # noqa: F401
    except ImportError:
        stub = os.path.join(_HERE, "vendor", "_pilstub")
        if os.path.isdir(stub) and stub not in sys.path:
            sys.path.append(stub)
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as rl_canvas

    fdir = os.path.join(font_dir(), "pdf")
    for w in ("Regular", "Medium", "SemiBold", "Bold"):
        fname = f"Plex-{w}"
        if fname not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(fname, os.path.join(fdir, f"IBMPlexSansArabic-{w}.ttf")))
    C = {k: HexColor(v) for k, v in PDF_COLORS.items()}

    with meter.lock:
        data = json.loads(json.dumps(meter.data))
        fore_wh = meter.month_forecast_wh()
    price = meter.cfg["price_per_kwh"]
    days = data["days"]
    ref = date.fromisoformat(day) if day else date.today()
    keys = _period_days(days, period, ref)
    sel = [days[k] for k in keys]
    total_wh = sum(d["wh"] for d in sel)
    total_s = sum(d["seconds"] for d in sel)
    avg_w = total_wh / (total_s / 3600) if total_s > 60 else 0.0
    today = ref
    # العنوان الفرعي كقطع منفصلة من اليمين لليسار، عشان التواريخ ما تنقلب جوّا الجملة العربية
    if period == "today":
        p_title = "اليوم" if ref == date.today() else "تقرير يوم"
        p_runs = [p_title, "  •  ", today.isoformat()]
    elif period == "month":
        p_title = "هذا الشهر"
        p_runs = [p_title, "  •  ", f"{AR_MONTHS[today.month - 1]} {today.year}"]
    else:
        p_title = "منذ البداية"
        p_runs = [p_title, "  •  ", "من ", keys[0], " حتى ", keys[-1]] if keys else [p_title, "  •  ", "لا توجد بيانات بعد"]

    W, H = A4
    M = 40                     # الهوامش
    R = W - M                  # الحافة اليمين (بداية الكتابة)
    c = rl_canvas.Canvas(path, pagesize=A4)
    c.setTitle(f"تقرير استهلاك الكهرباء - {p_title}")
    c.setAuthor("PowerMeter")
    page = [1]

    def font(style):
        w, s = PDF_TYPE[style]
        c.setFont(f"Plex-{w}", s)
        return s

    def text_r(x, y, t, style, color="ink"):
        font(style)
        c.setFillColor(C[color])
        c.drawRightString(x, y, _pdf_ar(t))

    def text_c(x, y, t, style, color="ink"):
        font(style)
        c.setFillColor(C[color])
        c.drawCentredString(x, y, _pdf_ar(t))

    def text_l(x, y, t, style, color="ink"):
        font(style)
        c.setFillColor(C[color])
        c.drawString(x, y, _pdf_ar(t))

    def runs_r(x, y, runs, style, color="ink"):
        """بيرسم قطع نص من اليمين لليسار، كل قطعة لحالها."""
        size = font(style)
        fname = f"Plex-{PDF_TYPE[style][0]}"
        c.setFillColor(C[color])
        for part in runs:
            t = _pdf_ar(part)
            c.drawRightString(x, y, t)
            x -= pdfmetrics.stringWidth(t, fname, size)

    def footer():
        c.setStrokeColor(C["line"])
        c.setLineWidth(0.6)
        c.line(M, 34, R, 34)
        text_r(R, 22, f"سعر الكيلوواط ساعة: {price:g} {SYM}  •  الأرقام تقديرية أثناء الشحن، ومقاسة على البطارية", "note", "muted")
        text_l(M, 22, f"صفحة {page[0]}", "note", "muted")

    def logo(x, y, s):
        c.setStrokeColor(C["green"])
        c.setLineWidth(s * 0.14)
        c.setLineCap(1)
        c.arc(x - s, y - s, x + s, y + s, startAng=-45, extent=270)
        c.setFillColor(C["green"])
        p = c.beginPath()
        pts = [(0.12, 0.55), (-0.28, -0.05), (-0.02, -0.05), (-0.12, -0.55), (0.3, 0.08), (0.04, 0.08)]
        p.moveTo(x + pts[0][0] * s, y + pts[0][1] * s)
        for px, py in pts[1:]:
            p.lineTo(x + px * s, y + py * s)
        p.close()
        c.drawPath(p, stroke=0, fill=1)

    def new_page():
        footer()
        c.showPage()
        page[0] += 1
        text_r(R, H - 46, f"تقرير استهلاك الكهرباء — {p_title}", "section")
        logo(M + 9, H - 42, 8)
        return H - 76

    # ---------- الرأس
    c.setFillColor(C["green"])
    c.rect(0, H - 8, W, 8, stroke=0, fill=1)
    name = (name if name is not None else meter.cfg.get("report_name", "")).strip()
    text_r(R, H - 62, "تقرير استهلاك الكهرباء", "title")
    hy = H - 84
    if name:
        text_r(R, hy, name, "name", "green_dark")
        hy -= 18
    runs_r(R, hy, p_runs, "subtitle", "muted")
    logo(M + 16, H - 58, 14)
    text_l(M + 36, H - 54, "PowerMeter", "td_strong", "ink")
    text_l(M + 36, H - 67, datetime.now().strftime("%Y-%m-%d  %H:%M"), "note", "muted")
    c.setStrokeColor(C["line"])
    c.setLineWidth(0.8)
    c.line(M, hy - 16, R, hy - 16)

    # ---------- البطاقات
    y = hy - 34
    cards = [
        ("الاستهلاك", f"{total_wh / 1000:.3f}", "كيلوواط ساعة"),
        ("التكلفة", f"{total_wh / 1000 * price:,.2f} {SYM}", f"على سعر {price:g} {SYM} للكيلو"),
        ("ساعات التشغيل", fmt_hours(total_s), "ساعة:دقيقة"),
        ("متوسط الاستهلاك", f"{avg_w:.1f}", "واط"),
    ]
    gap = 10
    cw = (R - M - gap * 3) / 4
    ch = 70
    for i, (label, value, note) in enumerate(cards):
        x1 = R - i * (cw + gap)
        x0 = x1 - cw
        c.setFillColor(C["soft"])
        c.setStrokeColor(C["line"])
        c.roundRect(x0, y - ch, cw, ch, 8, stroke=1, fill=1)
        c.setFillColor(C["green"])
        c.roundRect(x1 - 4, y - ch + 12, 3, ch - 24, 1.5, stroke=0, fill=1)
        text_r(x1 - 14, y - 20, label, "kpi_label", "muted")
        text_r(x1 - 14, y - 44, value, "kpi_value", "ink")
        text_r(x1 - 14, y - 60, note, "kpi_note", "muted")
    y -= ch + 14
    if period == "today":
        mk = _period_days(days, "month", ref)
        mwh = sum(days[k]["wh"] for k in mk)
        runs_r(R, y, [f"شهر {ref.month} حتى هذا اليوم: تم استهلاك ", f"{mwh / 1000:.3f}", " كيلوواط ساعة بتكلفة ",
                      f"{mwh / 1000 * price:,.2f} {SYM}"], "td", "green_dark")
        y -= 8
    if period == "month":
        text_r(R, y, f"التوقّع لنهاية الشهر حسب استهلاكك حتى الآن: {fore_wh / 1000:.2f} كيلوواط ساعة  •  "
                     f"{fore_wh / 1000 * price:,.2f} {SYM}", "td", "green_dark")
        y -= 8

    # ---------- الرسوم: أعمدة بالكيلوواط ساعة
    def hour_kwh(day_list):
        """كم كيلوواط ساعة انسحب في كل ساعة من ساعات اليوم (مجموع الفترة)."""
        return [(hour12(h), sum(d["hours"].get(str(h), {}).get("wh", 0.0) for d in day_list) / 1000)
                for h in range(24)]

    def kwh_label(v):
        return f"{v:.3f}" if v < 0.1 else f"{v:.2f}" if v < 10 else f"{v:.1f}"

    def bar_chart(y, title_runs, sub_runs, series, x_title, chH=118):
        if y - chH - 60 < 50:
            y = new_page()
        runs_r(R, y, title_runs, "section")
        if sub_runs:
            runs_r(R, y - 16, sub_runs, "td", "muted")
            y -= 16
        y -= 22
        left = M + 34
        peak = max([v for _, v in series] + [0.001])
        step = next((st for st in (0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20, 50, 100)
                     if peak / st <= 6), 200)
        n_lines = math.ceil(peak / step - 1e-9)
        top_v = n_lines * step
        base_y = y - chH
        c.setLineWidth(0.5)
        for i in range(n_lines + 1):
            gy = base_y + chH * i / n_lines
            c.setStrokeColor(C["line"])
            c.line(left, gy, R, gy)
            text_r(left - 5, gy - 2.5, f"{i * step:g}", "axis", "muted")
        text_r(left - 5, y + 8, "kWh", "axis", "muted")
        n = len(series)
        bw = (R - left) / max(n, 1)
        aw, asz = PDF_TYPE["axis"]
        widest = max((pdfmetrics.stringWidth(lab, f"Plex-{aw}", asz) for lab, _ in series), default=10)
        label_every = max(1, math.ceil((widest + 5) / bw))   # ما تتلاصق التسميات
        show_values = n <= 31
        for i, (lab, v) in enumerate(series):
            x0 = left + i * bw + bw * 0.16
            bh = chH * v / top_v if top_v else 0
            c.setFillColor(C["green"] if v > 0 else C["line"])
            c.rect(x0, base_y, bw * 0.68, max(bh, 0.8), stroke=0, fill=1)
            if show_values and v > 0:
                text_c(x0 + bw * 0.34, base_y + bh + 3, kwh_label(v), "bar_value", "green_dark")
            if i % label_every == 0:
                text_c(x0 + bw * 0.34, base_y - 11, lab, "axis", "muted")
        text_c((left + R) / 2, base_y - 24, x_title, "axis", "muted")
        return base_y - 44

    if charts is None:
        charts = meter.cfg.get("report_charts", ["hour", "day"])
    y -= 22
    span = {"today": "اليوم", "month": "هذا الشهر", "all": "منذ البداية"}[period]
    if "hour" in charts:
        y = bar_chart(y, ["الاستهلاك في كل ساعة"], [f"مجموع {span} • كيلوواط ساعة في كل ساعة من ساعات اليوم"],
                      hour_kwh(sel), "الساعة")
    chart_keys = keys if period != "today" else _period_days(days, "month", ref)
    if "day" in charts and chart_keys:
        series = [(f"{int(k[8:])}/{int(k[5:7])}", days[k]["wh"] / 1000) for k in chart_keys]
        tot = sum(v for _, v in series)
        y = bar_chart(y, ["الاستهلاك اليومي" if period != "today" else "أيام هذا الشهر"],
                      [f"كل الأيام • {len(chart_keys)} يوم • المجموع {tot:.3f} كيلوواط ساعة"],
                      series, "التاريخ")
    if "month" in charts and days:
        all_months = sorted({k[:7] for k in days})
        series = [(f"{int(mth[5:])}/{mth[:4]}", sum(d["wh"] for k, d in days.items() if k.startswith(mth)) / 1000)
                  for mth in all_months]
        y = bar_chart(y, ["الاستهلاك الشهري"],
                      [f"كل الأشهر • {len(all_months)} شهر • المجموع {sum(v for _, v in series):.3f} كيلوواط ساعة"],
                      series, "الشهر")

    # ---------- جدول عام (من اليمين لليسار، وبيكمّل بصفحة جديدة إذا طوّل)
    def table(title, cols, rows, y):
        """cols: [(العنوان، العرض، المحاذاة)] من اليمين لليسار."""
        row_h = 19
        if y < 120:
            y = new_page()
        text_r(R, y, title, "section")
        y -= 12

        def head(y):
            c.setFillColor(C["green_soft"])
            c.rect(M, y - row_h, R - M, row_h, stroke=0, fill=1)
            x = R
            for name, w, al in cols:
                if al == "r":
                    text_r(x - 8, y - 13, name, "th", "green_dark")
                else:
                    text_c(x - w / 2, y - 13, name, "th", "green_dark")
                x -= w
            return y - row_h

        y = head(y)
        for ri, row in enumerate(rows):
            if y - row_h < 50:
                y = new_page()
                y = head(y)
            if ri % 2 == 1:
                c.setFillColor(C["soft"])
                c.rect(M, y - row_h, R - M, row_h, stroke=0, fill=1)
            x = R
            for (name, w, al), val in zip(cols, row):
                style = "td_strong" if row is rows[-1] and str(row[0]) == "المجموع" else "td"
                if al == "r":
                    text_r(x - 8, y - 13, val, style)
                else:
                    text_c(x - w / 2, y - 13, val, style)
                x -= w
            y -= row_h
        c.setStrokeColor(C["line"])
        c.line(M, y, R, y)
        return y - 26

    tw = R - M
    if period == "today":
        d = days.get(today.isoformat(), empty_day())
        rows = [(hour12(h, True), f"{v['wh']:.1f}", f"{v['seconds'] / 60:.0f}",
                 f"{v['wh'] / (v['seconds'] / 3600):.1f}" if v["seconds"] > 30 else "-",
                 f"{v['wh'] / 1000 * price:.3f} {SYM}")
                for h, v in sorted(d["hours"].items(), key=lambda kv: int(kv[0])) if v["wh"] > 0]
        rows.append(("المجموع", f"{total_wh:.1f}", f"{total_s / 60:.0f}", f"{avg_w:.1f}",
                     f"{total_wh / 1000 * price:.2f} {SYM}"))
        y = table("تفاصيل الساعات", [("الساعة", tw * 0.2, "r"), ("الاستهلاك Wh", tw * 0.2, "c"),
                                     ("دقائق التشغيل", tw * 0.2, "c"), ("متوسط واط", tw * 0.2, "c"),
                                     ("التكلفة", tw * 0.2, "c")], rows, y)
    else:
        months = sorted({k[:7] for k in keys})
        if period == "all" and len(months) > 1:
            mrows = []
            for mth in months:
                mk = [k for k in keys if k.startswith(mth)]
                wh = sum(days[k]["wh"] for k in mk)
                sec = sum(days[k]["seconds"] for k in mk)
                mrows.append((f"{AR_MONTHS[int(mth[5:]) - 1]} {mth[:4]}", f"{wh / 1000:.3f}", fmt_hours(sec),
                              str(len(mk)), f"{wh / 1000 * price:,.2f} {SYM}"))
            mrows.append(("المجموع", f"{total_wh / 1000:.3f}", fmt_hours(total_s), str(len(keys)),
                          f"{total_wh / 1000 * price:,.2f} {SYM}"))
            y = table("الأشهر", [("الشهر", tw * 0.28, "r"), ("kWh", tw * 0.18, "c"), ("ساعات التشغيل", tw * 0.18, "c"),
                                 ("الأيام", tw * 0.14, "c"), ("التكلفة", tw * 0.22, "c")], mrows, y)
        rows = []
        for k in keys:
            d = days[k]
            rows.append((k, f"{d['wh'] / 1000:.3f}", fmt_hours(d["seconds"]),
                         f"{d['wh'] / (d['seconds'] / 3600):.1f}" if d["seconds"] > 60 else "-",
                         f"{d['wh'] / 1000 * price:,.2f} {SYM}"))
        rows.append(("المجموع", f"{total_wh / 1000:.3f}", fmt_hours(total_s), f"{avg_w:.1f}",
                     f"{total_wh / 1000 * price:,.2f} {SYM}"))
        y = table("الأيام", [("التاريخ", tw * 0.24, "r"), ("kWh", tw * 0.18, "c"), ("ساعات التشغيل", tw * 0.18, "c"),
                             ("متوسط واط", tw * 0.18, "c"), ("التكلفة", tw * 0.22, "c")], rows, y)

    # ---------- أكثر البرامج صرفاً
    apps = {}
    for d in sel:
        for n, wh in d.get("apps", {}).items():
            apps[n] = apps.get(n, 0.0) + wh
    top = sorted(apps.items(), key=lambda kv: -kv[1])[:10]
    if top:
        apps_total = sum(apps.values()) or 1
        rows = [(n if len(n) <= 40 else n[:39] + "…", f"{wh:.1f}", f"{wh / apps_total * 100:.0f}%",
                 f"{wh / 1000 * price:.3f} {SYM}") for n, wh in top]
        y = table("أكثر البرامج استهلاكاً (تقريبي)", [("البرنامج", tw * 0.46, "r"), ("Wh", tw * 0.16, "c"),
                                                  ("من استهلاك البرامج", tw * 0.18, "c"), ("التكلفة", tw * 0.2, "c")],
                  rows, y)
    if not keys:
        text_r(R, y, "لا توجد بيانات في هذه الفترة بعد.", "td", "muted")

    footer()
    c.save()


def reports_dir(cfg):
    d = cfg.get("reports_dir") or os.path.join(APP_DIR, "التقارير اليومية")
    os.makedirs(d, exist_ok=True)
    return d


def open_folder(path):
    try:
        if IS_WIN:
            os.startfile(path)
    except Exception:
        pass


class PdfDialog:
    """نافذة صغيرة: اختار الفترة وصدّر PDF."""

    def __init__(self, app):
        self.app = app
        w = self.w = tk.Toplevel(app.root)
        w.title("تصدير PDF")
        w.configure(bg=BG)
        w.resizable(False, False)
        w.minsize(S(400), 0)
        w.transient(app.root)
        lbl(w, "تصدير تقرير PDF", FG, 14, True, bg=BG).pack(anchor="e", padx=S(20), pady=(S(16), S(2)))
        lbl(w, "اختر الفترة التي تريد تقريراً عنها", DIM, 10, bg=BG).pack(anchor="e", padx=S(20))
        self.choice = tk.StringVar(value="month")
        box = tk.Frame(w, bg=BG)
        box.pack(fill="x", padx=S(20), pady=S(12))
        self.opts = {}
        for key, title, sub in (("today", "اليوم", date.today().isoformat()),
                                ("month", "هذا الشهر", f"{AR_MONTHS[date.today().month - 1]} {date.today().year}"),
                                ("all", "منذ البداية", "كل البيانات المحفوظة")):
            f = tk.Frame(box, bg=CARD, highlightthickness=S(2), highlightbackground=BORDER,
                         padx=S(16), pady=S(10), cursor="hand2")
            f.pack(fill="x", pady=S(4))
            t = lbl(f, title, FG, 12, True)
            t.pack(anchor="e")
            s2 = lbl(f, sub, DIM, 9)
            s2.pack(anchor="e")
            for wdg in (f, t, s2):
                wdg.bind("<Button-1>", lambda e, k=key: self.pick(k))
            self.opts[key] = f
        self.pick("month")
        lbl(w, "الرسوم البيانية في التقرير", DIM, 10, bg=BG).pack(anchor="e", padx=S(20), pady=(S(4), S(2)))
        saved = app.cfg.get("report_charts", ["hour", "day"])
        self.chart_vars = {}
        crow = tk.Frame(w, bg=BG)
        crow.pack(anchor="e", padx=S(14), pady=(0, S(10)))
        for key, title in (("hour", "لكل ساعة"), ("day", "لكل يوم"), ("month", "لكل شهر")):
            v = tk.BooleanVar(value=key in saved)
            tk.Checkbutton(crow, text=title, variable=v, bg=BG, fg=FG, selectcolor=CARD2,
                           activebackground=BG, activeforeground=FG, font=(FONT, 11),
                           highlightthickness=0, bd=0, cursor="hand2").pack(side="right", padx=S(6))
            self.chart_vars[key] = v
        lbl(w, "الاسم في التقرير", DIM, 10, bg=BG).pack(anchor="e", padx=S(20), pady=(S(4), S(4)))
        self.name = tk.StringVar(value=app.cfg.get("report_name", ""))
        ent = tk.Entry(w, textvariable=self.name, justify="right", font=(FONT, 12), bg=CARD, fg=FG,
                       insertbackground=FG, relief="flat", highlightthickness=S(1),
                       highlightbackground=BORDER, highlightcolor=GREEN)
        ent.pack(fill="x", padx=S(20), ipady=S(6))
        lbl(w, "يُحفظ آخر اسم كتبته", DIM, 8, bg=BG).pack(anchor="e", padx=S(20), pady=(S(3), S(12)))
        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", padx=S(20), pady=(0, S(18)))
        Btn(row, "تصدير", self.go, "primary").pack(side="right")
        Btn(row, "إلغاء", w.destroy, "normal").pack(side="right", padx=S(8))

    def pick(self, key):
        self.choice.set(key)
        for k, f in self.opts.items():
            f.config(highlightbackground=GREEN if k == key else BORDER)

    def go(self):
        from tkinter import filedialog
        period = self.choice.get()
        names = {"today": f"تقرير الكهرباء اليوم {date.today().isoformat()}",
                 "month": f"تقرير الكهرباء {date.today().strftime('%Y-%m')}",
                 "all": f"تقرير الكهرباء الكامل {date.today().isoformat()}"}
        start = os.path.join(os.path.expanduser("~"), "Documents")
        path = filedialog.asksaveasfilename(parent=self.w, title="حفظ التقرير", initialfile=names[period] + ".pdf",
                                            initialdir=start if os.path.isdir(start) else None,
                                            defaultextension=".pdf", filetypes=[("PDF", "*.pdf")])
        if not path:
            return
        name = self.name.get().strip()
        charts = [k for k in ("hour", "day", "month") if self.chart_vars[k].get()]
        changed = {}
        if name != self.app.cfg.get("report_name"):
            changed["report_name"] = name
        if charts != self.app.cfg.get("report_charts"):
            changed["report_charts"] = charts
        if changed:
            self.app.cfg.update(changed)
            try:
                disk = load_json(CONFIG_PATH, {})
                disk.update(changed)
                save_json(CONFIG_PATH, disk)
            except Exception:
                pass
        try:
            export_pdf(self.app.meter, path, period, name, charts)
        except Exception as e:
            messagebox.showwarning("تصدير PDF", f"تعذّر التصدير:\n{e}", parent=self.w)
            return
        self.w.destroy()
        self.app.status.config(text="تم حفظ تقرير PDF")
        if IS_WIN:
            try:
                os.startfile(path)
            except Exception:
                pass


class SettingsDialog:
    """الإعدادات: حد التحذير بالواط، إشعار الاستهلاك العالي، سعر الكيلو، صوت الحد الشهري، التقارير اليومية."""

    def __init__(self, app):
        self.app = app
        cfg = app.cfg
        rtl = LANG != "en"
        side, anchor = ("right", "e") if rtl else ("left", "w")
        self.side = side
        w = self.w = tk.Toplevel(app.root)
        w.title(L_("الإعدادات", "Settings"))
        w.configure(bg=BG)
        w.resizable(False, False)
        w.minsize(S(440), 0)
        w.transient(app.root)
        lbl(w, L_("الإعدادات", "Settings"), FG, 15, True, bg=BG).pack(anchor=anchor, padx=S(20), pady=(S(16), S(10)))

        def card(title, sub):
            f = tk.Frame(w, bg=CARD, highlightthickness=S(1), highlightbackground=BORDER, padx=S(16), pady=S(10))
            f.pack(fill="x", padx=S(20), pady=S(4))
            lbl(f, title, FG, 11, True).pack(anchor=anchor)
            if sub:
                lbl(f, sub, DIM, 9).pack(anchor=anchor)
            return f

        def entry(parent, value, width=8):
            v = tk.StringVar(value=value)
            e = tk.Entry(parent, textvariable=v, justify="center", width=width, font=(FONT, 12), bg=CARD2, fg=FG,
                         insertbackground=FG, relief="flat", highlightthickness=S(1),
                         highlightbackground=BORDER, highlightcolor=GREEN)
            return v, e

        def check(parent, text, value):
            v = tk.BooleanVar(value=value)
            tk.Checkbutton(parent, text=text, variable=v, bg=CARD, fg=FG, selectcolor=CARD2,
                           activebackground=CARD, activeforeground=FG, font=(FONT, 11),
                           highlightthickness=0, bd=0, cursor="hand2").pack(anchor=anchor, pady=(S(4), 0))
            return v

        # 1) حد التحذير بالواط + 2) الإشعار
        hw = cfg.get("high_watts") or 0
        f = card(L_("تحذير الاستهلاك العالي", "High usage warning"),
                 L_("ينبّهك إذا بقي الاستهلاك فوق هذا الحد لأكثر من دقيقة (0 = تلقائي)",
                    "Warns you if usage stays above this for over a minute (0 = automatic)"))
        row = tk.Frame(f, bg=CARD)
        row.pack(anchor=anchor, pady=(S(8), 0))
        self.watts, e = entry(row, f"{hw:g}")
        e.pack(side=side)
        lbl(row, L_("واط", "W"), DIM, 10).pack(side=side, padx=S(6))
        for v in (0, 100, 200, 300):
            Btn(row, L_("تلقائي", "Auto") if v == 0 else str(v), lambda vv=v: self.watts.set(str(vv)),
                "normal").pack(side=side, padx=S(3))
        self.notify = check(f, L_("أرسل إشعاراً عند تجاوز الحد", "Send a notification when exceeded"),
                            cfg.get("high_notify", True))

        # 3) العملة وسعر الكيلو
        f = card(L_("العملة وسعر الكيلوواط ساعة", "Currency & price per kWh"),
                 L_("اكتب السعر بالعملة التي تختارها؛ تُحسب كل التكاليف عليه",
                    "Enter the price in the currency you pick; all costs use it"))
        row = tk.Frame(f, bg=CARD)
        row.pack(anchor=anchor, pady=(S(8), 0))
        self.price, e = entry(row, f"{cfg.get('price_per_kwh', 37):g}")
        e.pack(side=side)
        self.currency = cfg.get("currency", "ILS")
        self.cur_btn = tk.Menubutton(row, font=(FONT, 10, "bold"), bg=CARD2, fg=FG, activebackground=CARD2,
                                     activeforeground=FG, relief="flat", highlightthickness=S(1),
                                     highlightbackground=BORDER, padx=S(10), pady=S(5), cursor="hand2",
                                     indicatoron=True)
        menu = tk.Menu(self.cur_btn, tearoff=0, bg=CARD2, fg=FG, activebackground=GREEN_DIM,
                       activeforeground=FG, font=(FONT, 10))
        for code, sym, ar, en in CURRENCIES:
            menu.add_command(label=f"{sym}   {L_(ar, en)}  ({code})", command=lambda c=code: self.pick_currency(c))
        self.cur_btn.configure(menu=menu)
        self.cur_btn.pack(side=side, padx=S(8))
        self.pick_currency(self.currency)

        # 4) صوت الحد الشهري + 5) التقارير اليومية
        f = card(L_("التنبيهات والتقارير", "Alerts & reports"), "")
        self.sound = check(f, L_("صوت عند بلوغ الحد الشهري", "Play a sound at the monthly limit"),
                           cfg.get("alert_sound", True))
        self.daily = check(f, L_("حفظ تقرير PDF تلقائياً كل يوم", "Save a PDF report automatically every day"),
                           cfg.get("daily_reports", True))

        self.err = lbl(w, "", A_RED, 9, bg=BG)
        self.err.pack(anchor=anchor, padx=S(20), pady=(S(4), 0))
        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", padx=S(20), pady=(S(6), S(18)))
        Btn(row, L_("حفظ", "Save"), self.save, "primary").pack(side=side)
        Btn(row, L_("إلغاء", "Cancel"), w.destroy, "normal").pack(side=side, padx=S(8))
        w.bind("<Return>", lambda e: self.save())
        w.bind("<Escape>", lambda e: w.destroy())
        try:                                     # بنص النافذة الرئيسية
            w.update_idletasks()
            r = app.root
            x = r.winfo_rootx() + (r.winfo_width() - w.winfo_reqwidth()) // 2
            y = r.winfo_rooty() + (r.winfo_height() - w.winfo_reqheight()) // 3
            w.geometry(f"+{max(0, x)}+{max(0, y)}")
            w.grab_set()
            w.focus_force()
        except Exception:
            pass

    def pick_currency(self, code):
        self.currency = code
        for c, sym, ar, en in CURRENCIES:
            if c == code:
                self.cur_btn.configure(text=f"{sym}  {L_(ar, en)}")

    def save(self):
        try:
            watts = float(self.watts.get().strip() or 0)
            price = float(self.price.get().strip())
            if watts < 0 or watts > 2000 or price <= 0 or price > 10000:
                raise ValueError
        except ValueError:
            self.err.config(text=L_("تأكد أن الأرقام صحيحة", "Please check the numbers"))
            return
        self.app._save_cfg(high_watts=watts, price_per_kwh=price, high_notify=bool(self.notify.get()),
                           alert_sound=bool(self.sound.get()), daily_reports=bool(self.daily.get()),
                           currency=self.currency)
        changed = SYM != dict((c[0], c[1]) for c in CURRENCIES).get(self.currency, "₪")
        set_currency(self.currency)
        self.w.destroy()
        if changed:
            self.app.build()
        self.app.status.config(text=L_("تم حفظ الإعدادات", "Settings saved"))
        try:
            self.app.refresh()
        except Exception:
            pass


# ---------------------------------------------------------------- أيقونة جنب الساعة + إشعارات
class IcoImage:
    """بديل صغير عن Pillow: pystray بس بيحتاج يحفظ الأيقونة كملف ico."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        self.size = (256, 256)

    def save(self, f, format=None, **kw):
        f.write(self.data)


class Tray:
    def __init__(self, app):
        self.app = app
        self.icon = None
        self.ok = False
        if not IS_WIN:
            return
        try:
            import pystray
            base = getattr(sys, "_MEIPASS", APP_DIR)
            img = IcoImage(os.path.join(base, "icon.ico"))
            q = app.queue
            menu = pystray.Menu(
                pystray.MenuItem(lambda item: L_("فتح العدّاد", "Open meter"), lambda: q.put("show"), default=True),
                pystray.MenuItem(lambda item: L_("كل البرامج", "All apps"), lambda: q.put("apps")),
                pystray.MenuItem(lambda item: L_("الإحصائيات", "Statistics"), lambda: q.put("stats")),
                pystray.MenuItem(lambda item: L_("تقرير PDF", "PDF report"), lambda: q.put("pdf")),
                pystray.MenuItem(lambda item: L_("التقارير اليومية", "Daily reports"), lambda: q.put("reports")),
                pystray.MenuItem(lambda item: L_("الإعدادات", "Settings"), lambda: q.put("settings")),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(lambda item: L_("خروج", "Exit"), lambda: q.put("quit")),
            )
            self.icon = pystray.Icon("PowerMeter", img, "PowerMeter", menu)
            self.icon.run_detached()
            self.ok = True
        except Exception:
            self.ok = False

    def tooltip(self, text):
        if self.ok:
            try:
                self.icon.title = text[:120]
            except Exception:
                pass

    def notify(self, title, msg):
        if self.ok:
            try:
                self.icon.notify(msg, title)
                return True
            except Exception:
                pass
        return False

    def stop(self):
        if self.ok:
            try:
                self.icon.stop()
            except Exception:
                pass


# ---------------------------------------------------------------- عناصر الواجهة
class Gauge:
    """عداد دائري أخضر بيتحرك بنعومة."""
    START, SWEEP = 225, 270

    def __init__(self, parent, size=170, bg=None, big=30):
        bg = bg or CARD
        s = self.SIZE = size
        self.c = tk.Canvas(parent, width=s, height=int(s * 0.86), bg=bg, highlightthickness=0)
        self.shown = 0.0
        self.scale_max = 60
        pad, w = int(s * 0.08), max(8, int(s * 0.065))
        box = (pad, pad, s - pad, s - pad)
        self.c.create_arc(*box, start=self.START, extent=-self.SWEEP, style="arc", outline=TRACK, width=w)
        self.glow = self.c.create_arc(*box, start=self.START, extent=0, style="arc", outline=GREEN_GLOW, width=w + 10)
        self.arc = self.c.create_arc(*box, start=self.START, extent=0, style="arc", outline=GREEN, width=w)
        self.dot = self.c.create_oval(0, 0, 0, 0, fill="#c9ffe0", outline="")
        self.cx = self.cy = s / 2
        self.r = (s - 2 * pad) / 2
        self.value = self.c.create_text(self.cx, self.cy - s * 0.04, text="0", fill=FG, font=(FONT, big, "bold"))
        self.unit = self.c.create_text(self.cx, self.cy + s * 0.17, text="واط", fill=GREEN, font=(FONT, max(9, big // 3), "bold"))
        self.max_lbl = self.c.create_text(s * 0.78, s * 0.8, text="", fill=DIM, font=(FONT, 8))
        self.c.create_text(s * 0.22, s * 0.8, text="0", fill=DIM, font=(FONT, 8))
        self.ticks = []
        self._draw_ticks()

    def _draw_ticks(self):
        for t in self.ticks:
            self.c.delete(t)
        self.ticks = []
        for i in range(11):
            a = math.radians(self.START - self.SWEEP * i / 10)
            r1, r2 = self.r * 0.8, self.r * (0.72 if i % 5 == 0 else 0.76)
            self.ticks.append(self.c.create_line(
                self.cx + r1 * math.cos(a), self.cy - r1 * math.sin(a),
                self.cx + r2 * math.cos(a), self.cy - r2 * math.sin(a),
                fill=DIM if i % 5 == 0 else GREEN_DIM, width=2))
        self.c.itemconfig(self.max_lbl, text=str(self.scale_max))

    def update(self, target):
        new_max = nice_max(max(target, 30))
        if new_max > self.scale_max:
            self.scale_max = new_max
            self._draw_ticks()
        self.shown += (target - self.shown) * 0.18
        frac = max(0.0, min(self.shown / self.scale_max, 1.0))
        ext = -self.SWEEP * frac
        self.c.itemconfig(self.arc, extent=ext if frac > 0.003 else -0.5)
        self.c.itemconfig(self.glow, extent=ext if frac > 0.003 else 0)
        a = math.radians(self.START + ext)
        x, y = self.cx + self.r * math.cos(a), self.cy - self.r * math.sin(a)
        d = max(4, self.SIZE * 0.03)
        self.c.coords(self.dot, x - d, y - d, x + d, y + d)
        self.c.itemconfig(self.value, text=f"{self.shown:.0f}" if self.shown >= 10 else f"{self.shown:.1f}")


def card(parent, accent=False):
    return tk.Frame(parent, bg=CARD, highlightthickness=1,
                    highlightbackground=GREEN_DIM if accent else BORDER, padx=S(16), pady=S(12))


def lbl(parent, text="", fg=None, size=10, bold=False, bg=None, **kw):
    # الألوان الافتراضية بتنقرا وقت الاستدعاء (مش وقت التعريف) عشان تمشي مع الوضع الفاتح/الداكن
    return tk.Label(parent, text=text, bg=bg or CARD, fg=fg or FG, font=(FONT, size, "bold" if bold else "normal"), **kw)


class Btn(tk.Label):
    def __init__(self, parent, text, cmd, kind="normal", bg_parent=None):
        dark = CURRENT_THEME != "light"
        colors = {"primary": (GREEN, "#06210f" if dark else "#ffffff", "#5cf0a0" if dark else "#34c262"),
                  "normal": (CARD2, FG, "#25312d" if dark else "#e2e8e6"),
                  "ghost": (CARD, CYAN, "#1b2523" if dark else "#eef3f1")}
        self.bg0, fg, self.hover = colors[kind]
        super().__init__(parent, text=text, bg=self.bg0, fg=fg, font=(FONT, 10, "bold"),
                         padx=S(16), pady=S(7), cursor="hand2", highlightthickness=1,
                         highlightbackground=BORDER)
        self.bind("<Button-1>", lambda e: cmd())
        self.bind("<Enter>", lambda e: self.config(bg=self.hover))
        self.bind("<Leave>", lambda e: self.config(bg=self.bg0))


class ValueCard:
    def __init__(self, parent, title, accent=False):
        self.f = card(parent, accent)
        lbl(self.f, title, DIM, 10).pack(anchor="e")
        self.value = lbl(self.f, "-", FG, 22, True)
        self.value.pack(anchor="e", pady=(S(4), S(0)))
        self.sub1 = lbl(self.f, "", DIM, 9)
        self.sub1.pack(anchor="e")
        self.sub2 = lbl(self.f, "", DIM, 9)
        self.sub2.pack(anchor="e")


class StatsWindow:
    def __init__(self, app):
        self.app, self.meter, self.cfg = app, app.meter, app.meter.cfg
        w = self.w = tk.Toplevel(app.root)
        w.title("الإحصائيات")
        w.geometry(f"{S(720)}x{S(690)}")
        w.configure(bg=BG)
        style = ttk.Style(w)
        style.theme_use("clam")
        style.configure("G.Treeview", background=CARD, fieldbackground=CARD, foreground=FG,
                        rowheight=S(28), borderwidth=0, font=(FONT, 10))
        style.configure("G.Treeview.Heading", background=CARD2, foreground=GREEN,
                        font=(FONT, 10, "bold"), borderwidth=0)
        style.map("G.Treeview", background=[("selected", GREEN_DIM)])
        style.configure("G.TNotebook", background=BG, borderwidth=0)
        style.configure("G.TNotebook.Tab", background=CARD2, foreground=DIM, padding=(14, 6), font=(FONT, 10))
        style.map("G.TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", GREEN)])

        nb = ttk.Notebook(w, style="G.TNotebook")
        nb.pack(fill="both", expand=True, padx=S(10), pady=S(10))

        days_tab = tk.Frame(nb, bg=BG)
        nb.add(days_tab, text="  الأيام  ")
        cols = ("avg", "cost", "hours", "kwh", "date")
        self.tree = ttk.Treeview(days_tab, columns=cols, show="headings", style="G.Treeview", height=8)
        heads = {"date": "التاريخ", "kwh": "kWh", "hours": "ساعات التشغيل", "cost": "التكلفة", "avg": "متوسط واط"}
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, anchor="center", width=130)
        self.tree.pack(fill="x", pady=(S(6), S(8)))
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.draw_hours())
        self.hours_title = lbl(days_tab, "", FG, 11, True, bg=BG)
        self.hours_title.pack(anchor="e", padx=S(6))
        self.chart = tk.Canvas(days_tab, height=S(210), bg=CARD, highlightthickness=0)
        self.chart.pack(fill="x", pady=S(6))
        self.hover = lbl(days_tab, "مرّر المؤشر فوق أي ساعة لعرض تفاصيلها", DIM, 9, bg=BG)
        self.hover.pack()
        self.chart.bind("<Motion>", self.on_hover)
        self.chart.bind("<Configure>", lambda e: self.draw_hours())
        self.bars = []

        apps_tab = tk.Frame(nb, bg=BG)
        nb.add(apps_tab, text="  البرامج حسب اليوم  ")
        acols = ("cost", "wh", "name")
        self.atree = ttk.Treeview(apps_tab, columns=acols, show="headings", style="G.Treeview")
        for c, t, wd in (("name", "البرنامج", 330), ("wh", "Wh (تقريبي)", 150), ("cost", "التكلفة", 150)):
            self.atree.heading(c, text=t)
            self.atree.column(c, anchor="center", width=wd)
        self.atree_title = lbl(apps_tab, "", FG, 11, True, bg=BG)
        self.atree_title.pack(anchor="e", padx=S(6), pady=(S(6), S(0)))
        self.atree.pack(fill="both", expand=True, pady=S(6))

        ses_tab = tk.Frame(nb, bg=BG)
        nb.add(ses_tab, text="  الجلسات (قبل إعادة الضبط)  ")
        scols = ("cost", "kwh", "dur", "end", "start")
        self.stree = ttk.Treeview(ses_tab, columns=scols, show="headings", style="G.Treeview")
        sheads = {"start": "البداية", "end": "النهاية", "dur": "المدة", "kwh": "kWh", "cost": "التكلفة"}
        for c in scols:
            self.stree.heading(c, text=sheads[c])
            self.stree.column(c, anchor="center", width=130)
        self.stree.pack(fill="both", expand=True, pady=S(6))
        self.fill()

    def fill(self):
        with self.meter.lock:
            days = json.loads(json.dumps(self.meter.data["days"]))
            sessions = list(self.meter.data["sessions"])
        self.days = days
        price = self.cfg["price_per_kwh"]
        for k in sorted(days, reverse=True):
            d = days[k]
            avg = d["wh"] / (d["seconds"] / 3600) if d["seconds"] > 60 else 0
            self.tree.insert("", "end", iid=k, values=(
                f"{avg:.1f}", money(d["wh"] / 1000 * price), fmt_hours(d["seconds"]), f"{d['wh'] / 1000:.3f}", k))
        for s in reversed(sessions):
            self.stree.insert("", "end", values=(
                money(s["wh"] / 1000 * price), f"{s['wh'] / 1000:.3f}", fmt_hours(s["seconds"]),
                s["end"].replace("T", "  "), s["start"].replace("T", "  ")))
        if days:
            first = max(days)
            self.tree.selection_set(first)
            self.tree.focus(first)

    def draw_hours(self):
        sel = self.tree.selection()
        c = self.chart
        c.delete("all")
        self.bars = []
        if not sel:
            return
        key = sel[0]
        day = self.days.get(key, empty_day())
        hours = day["hours"]
        self.hours_title.config(text=f"الاستهلاك بالساعة — {key}")
        price = self.cfg["price_per_kwh"]
        self.atree_title.config(text=f"البرامج يوم {key}")
        self.atree.delete(*self.atree.get_children())
        for name, wh in sorted(day.get("apps", {}).items(), key=lambda kv: -kv[1])[:60]:
            self.atree.insert("", "end", values=(money(wh / 1000 * price), f"{wh:.1f}", name))

        W, H = max(c.winfo_width(), S(400)), S(210)
        left, right, top, bottom = S(34), S(10), S(16), S(28)
        vals = [hours.get(str(h), {"wh": 0, "seconds": 0}) for h in range(24)]
        top_v = max([v["wh"] for v in vals] + [1])
        bw = (W - left - right) / 24
        for i in range(5):
            y = top + (H - top - bottom) * i / 4
            c.create_line(left, y, W - right, y, fill=CARD2)
            c.create_text(left - S(6), y, text=f"{top_v * (1 - i / 4):.0f}", fill=DIM, font=(FONT, 7), anchor="e")
        c.create_text(left - S(6), S(6), text="Wh", fill=DIM, font=(FONT, 7), anchor="e")
        for h, v in enumerate(vals):
            x0 = left + h * bw + 2
            x1 = x0 + bw - 4
            y1 = H - bottom
            y0 = y1 - (H - top - bottom) * v["wh"] / top_v
            if v["wh"] > 0:
                c.create_rectangle(x0, y0, x1, y1, fill=GREEN, outline="")
            else:
                c.create_rectangle(x0, y1 - 2, x1, y1, fill=TRACK, outline="")
            if h % 3 == 0:
                c.create_text((x0 + x1) / 2, y1 + S(12), text=hour12(h), fill=DIM, font=(FONT, 8))
            self.bars.append((x0, x1, h, v))

    def on_hover(self, e):
        price = self.cfg["price_per_kwh"]
        for x0, x1, h, v in self.bars:
            if x0 - 2 <= e.x <= x1 + 2:
                avg = v["wh"] / (v["seconds"] / 3600) if v["seconds"] > 30 else 0
                self.hover.config(
                    text=f"الساعة {hour12(h, True)}   •   الاستهلاك {v['wh']:.1f} Wh   •   {money(v['wh'] / 1000 * price)}   •   "
                         f"مدة التشغيل {v['seconds'] / 60:.0f} دقيقة   •   متوسط {avg:.1f} واط", fg=FG)
                return


class AppsWindow:
    def __init__(self, app):
        self.app, self.meter = app, app.meter
        w = self.w = tk.Toplevel(app.root)
        w.title("كل البرامج")
        w.geometry(f"{S(640)}x{S(560)}")
        w.configure(bg=BG)
        style = ttk.Style(w)
        style.theme_use("clam")
        style.configure("G.Treeview", background=CARD, fieldbackground=CARD, foreground=FG,
                        rowheight=S(28), borderwidth=0, font=(FONT, 10))
        style.configure("G.Treeview.Heading", background=CARD2, foreground=GREEN,
                        font=(FONT, 10, "bold"), borderwidth=0)
        lbl(w, "البرامج التي تستهلك الكهرباء", FG, 14, True, bg=BG).pack(anchor="e", padx=S(14), pady=(S(12), S(0)))
        lbl(w, "تقريبي: الاستهلاك الزائد عن الحد الأساسي للمعالج موزّع حسب استخدام كل برنامج له",
            DIM, 9, bg=BG).pack(anchor="e", padx=S(14))
        cols = ("today_cost", "today", "now", "name")
        self.tree = ttk.Treeview(w, columns=cols, show="headings", style="G.Treeview")
        for c, t, wd in (("name", "البرنامج", 260), ("now", "الواط الآن", 110),
                         ("today", "اليوم Wh", 110), ("today_cost", "تكلفة اليوم", 120)):
            self.tree.heading(c, text=t)
            self.tree.column(c, anchor="center", width=wd)
        self.tree.pack(fill="both", expand=True, padx=S(12), pady=S(10))
        self.refresh()

    def refresh(self):
        if not self.w.winfo_exists():
            return
        m, price = self.meter, self.meter.cfg["price_per_kwh"]
        now = dict(self.app.tracker.now)
        with m.lock:
            today = dict(m.day().get("apps", {}))
            other = m.device - m.cpu - m.gpu
        names = sorted(set(now) | set(today), key=lambda n: (-now.get(n, 0), -today.get(n, 0)))[:80]
        self.tree.delete(*self.tree.get_children())
        self.tree.insert("", "end", values=("", "", f"{max(other, 0):.1f}", "الشاشة وبقية المكوّنات"))
        self.tree.insert("", "end", values=("", "", f"{self.app.tracker.idle_w:.1f}", "المعالج في وضع الخمول (أساسي)"))
        for n in names:
            self.tree.insert("", "end", values=(
                money(today.get(n, 0) / 1000 * price), f"{today.get(n, 0):.1f}", f"~{now.get(n, 0):.1f}", n))
        self.w.after(3000, self.refresh)


# ---------------------------------------------------------------- النافذة الرئيسية
# ---------------------------------------------------------------- تصميم Apple + Liquid Glass
# النافذة الرئيسية Canvas واحد: خلفية عريضة مغبّشة، وفوقها لوحات زجاج شفافة (PNG فيه شفافية)
# مقسومة لـ 3 قطع، فبتتمدّد لأي عرض. الأزرار والمفاتيح كمان صور ناعمة الحواف.
PANEL_TYPES = {            # نوع اللوحة: (الطول، نصف قطر الزوايا، تلوين أخضر)
    "hero": (224, 30, True), "tile": (106, 24, False), "apps": (60, 22, False),
    "proj": (132, 26, False), "low": (150, 24, False), "sum": (48, 20, False),
}
PANEL_PAD = 26             # مساحة الظل حوالين كل لوحة
BG_W, BG_H = 2600, 1500    # الخلفية أعرض من أي شاشة، والنافذة بتعرض جزء منها
CONTENT_H = 892            # طول المحتوى (منطقي)
CONTENT_W = 1180           # أقصى عرض للمحتوى: بالشاشات الكبيرة بيضل بالنص وما بيتمطّط
DEFAULT_W, MIN_W, MIN_H = 1180, 1040, 470
INSTAGRAM_URL = "https://www.instagram.com/i0sama18/"

# ألوان Apple (بتتغيّر مع الوضع الداكن/الفاتح عن طريق apply_theme)
A_LABEL = "#F5F7F6"
A_SECOND = "#A9B3AF"
A_TERT = "#76817D"
A_GREEN = "#30D158"
A_YELLOW = "#FFD60A"
A_ORANGE = "#FF9F0A"
A_CYAN = "#64D2FF"
A_RED = "#FF453A"
A_BG = "#0b1311"
A_BLUE = "#0A84FF"
A_BLUE_H = "#5AB0FF"
FONT_MD = "IBM Plex Sans Arabic Medm"
FONT_SB = "IBM Plex Sans Arabic SmBld"
A_TRACK = "#2e4a3f"        # مسار العداد
A_SEP = "#3b4a47"          # الخطوط الفاصلة
A_ON_GREEN = "#04210d"     # نص فوق الأخضر
A_KNOB_TXT = "#F5F7F6"     # نص الخيار المختار بمفتاح (فاتح/داكن)

THEMES = {
    "dark": dict(A_LABEL="#F5F7F6", A_SECOND="#A9B3AF", A_TERT="#76817D", A_GREEN="#30D158",
                 A_YELLOW="#FFD60A", A_ORANGE="#FF9F0A", A_CYAN="#64D2FF", A_RED="#FF453A",
                 A_BG="#0b1311", A_BLUE="#0A84FF", A_BLUE_H="#5AB0FF", A_TRACK="#2e4a3f",
                 A_SEP="#3b4a47", A_ON_GREEN="#04210d", A_KNOB_TXT="#F5F7F6",
                 BG="#0d1110", CARD="#151c1a", CARD2="#1b2421", TRACK="#1e2a26", FG="#e9f1ed",
                 DIM="#7f8f88", BORDER="#24302c", GREEN="#30D158", GREEN_DIM="#1f6b45"),
    "light": dict(A_LABEL="#1C1C1E", A_SECOND="#5B6360", A_TERT="#8A918E", A_GREEN="#1FA347",
                  A_YELLOW="#C99400", A_ORANGE="#E07800", A_CYAN="#0A7EC2", A_RED="#E5352B",
                  A_BG="#eaf0ee", A_BLUE="#007AFF", A_BLUE_H="#3395FF", A_TRACK="#d3dcd9",
                  A_SEP="#cfd8d5", A_ON_GREEN="#ffffff", A_KNOB_TXT="#1C1C1E",
                  BG="#f2f5f4", CARD="#ffffff", CARD2="#eef2f1", TRACK="#dfe6e3", FG="#1c1c1e",
                  DIM="#6b7471", BORDER="#d5ddda", GREEN="#1FA347", GREEN_DIM="#bfe8cc"),
}
CURRENT_THEME = "dark"
LANG = "ar"


def apply_theme(name):
    """بيبدّل ألوان كل البرنامج (النافذة الرئيسية والنوافذ الثانية)."""
    global CURRENT_THEME
    CURRENT_THEME = name if name in THEMES else "dark"
    globals().update(THEMES[CURRENT_THEME])


def ltr_numbers(text):
    """بالعربي: كل رقم مع وحدته (₪ / % / kWh) بيتلف بـ LRE…PDF، فويندوز ما بيقلب ترتيبه
    ولا بيفصل الشيكل عن الرقم."""
    global _NUM_RUN
    if LANG == "en" or not text:
        return text
    has_ar = any("\u0600" <= ch <= "\u06FF" for ch in text)
    if any(ch.isdigit() for ch in text):
        if _NUM_RUN is None:
            import re
            syms = "|".join(re.escape(c[1]) for c in CURRENCIES)
            _NUM_RUN = re.compile(r"(?:(?:" + syms + r")\s?)?\d[\d.,:/\-]*(?:\s?(?:" + syms + r"|%|kWh))?")
        text = _NUM_RUN.sub(lambda m: "\u202A" + m.group(0) + "\u202C", text)
    if has_ar and IS_WIN:
        text = "\u202B" + text + "\u202C"      # السطر كله من اليمين لليسار
    return text


def log_error():
    """أي خطأ بينكتب بـ error.log جنب البرنامج بدل ما يعلّق."""
    import traceback
    try:
        with open(os.path.join(APP_DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S}\n{traceback.format_exc()}")
    except Exception:
        pass


def L_(ar, en):
    """النص حسب لغة الواجهة."""
    return en if LANG == "en" else ar


def process_usage():
    """كم بيستهلك البرنامج نفسه: (الرام بالميغابايت، المعالج %). عمرها ما بترمي خطأ."""
    try:
        return _process_usage()
    except Exception:
        return 0.0, 0.0


def _process_usage():
    now = time.time()
    if IS_WIN:
        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t)]
        k = ctypes.windll.kernel32
        hp = wintypes.HANDLE(-1)        # GetCurrentProcess() = المعرّف الوهمي -1
        pmc = PMC()
        pmc.cb = ctypes.sizeof(pmc)
        ram = 0.0
        try:
            if ctypes.windll.psapi.GetProcessMemoryInfo(hp, ctypes.byref(pmc), pmc.cb):
                ram = pmc.PrivateUsage / 1048576
        except Exception:
            pass
        c, e, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        cpu_s = 0.0
        if k.GetProcessTimes(hp, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
            cpu_s = (_ft(kt) + _ft(ut)) / 1e7
    else:
        import resource
        ram = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        cpu_s = time.process_time()
    prev = getattr(process_usage, "_prev", None)
    process_usage._prev = (now, cpu_s)
    pct = 0.0
    if prev and now > prev[0]:
        pct = max(0.0, (cpu_s - prev[1]) / (now - prev[0]) / (os.cpu_count() or 1) * 100)
    return ram, pct


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    t = max(0.0, min(1.0, t))
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def watt_color(w):
    """أخضر لحد 60 واط، وبعدها تدرّج: أصفر ← برتقالي ← أحمر."""
    stops = [(60, A_GREEN), (75, A_YELLOW), (90, A_ORANGE), (110, A_RED)]
    if w <= stops[0][0]:
        return A_GREEN
    for (w0, c0), (w1, c1) in zip(stops, stops[1:]):
        if w <= w1:
            return mix(c0, c1, (w - w0) / (w1 - w0))
    return A_RED


def glass_fonts(root):
    """سلّم الخطوط على طريقة Apple: عنوان كبير، أرقام واضحة، وتسميات هادية."""
    from tkinter import font as tkfont
    fam = set(tkfont.families(root))
    md = FONT_MD if FONT_MD in fam else FONT
    sb = FONT_SB if FONT_SB in fam else FONT
    sbw = "normal" if sb != FONT else "bold"
    return {
        "title": (FONT, 22, "bold"), "hero": (FONT, 36, "bold"), "value": (sb, 19, sbw),
        "proj": (sb, 20, sbw), "head": (sb, 12, sbw), "cap": (md, 10), "body": (FONT, 10),
        "foot": (FONT, 9), "btn": (sb, 10, sbw), "gauge": (FONT, 26, "bold"), "gauge_unit": (md, 9),
    }


def documents_dir():
    """مجلد المستندات الحقيقي (حتى لو ويندوز نقله)."""
    if IS_WIN:
        try:
            import uuid

            class _G(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                            ("d", ctypes.c_ubyte * 8)]
            u = uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7")
            g = _G(u.fields[0], u.fields[1], u.fields[2])
            for i, b in enumerate(u.bytes[8:]):
                g.d[i] = b
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def session_path():
    d = os.path.join(documents_dir(), "PowerMeter")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = APP_DIR
    return os.path.join(d, "من أول ما شغّلت.json")


def play_chime():
    """صوت إنجاز هادي (assets/chime.wav)."""
    path = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "assets", "chime.wav")
    if IS_WIN and os.path.exists(path):
        try:
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except Exception:
            pass


class Glass:
    """بيحمّل الخلفية وقطع الزجاج للتكبير المناسب، وبيركّب لوحات وكبسولات بأي عرض."""

    def __init__(self, root, theme="dark"):
        global UI_SCALE
        self.root = root
        base = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "assets")
        sfx = "_light" if theme == "light" else ""
        meta = load_json(os.path.join(base, f"atlas{sfx}.json"), {})
        self.ok = False
        self.cache = {}
        if not meta:
            return
        tags = sorted(meta, key=lambda t: abs(int(t) / 100.0 - UI_SCALE))
        tag = tags[0]
        try:
            self.bg = tk.PhotoImage(master=root, file=os.path.join(base, f"bg{sfx}@{tag}.png"))
            self.atlas = tk.PhotoImage(master=root, file=os.path.join(base, f"atlas{sfx}@{tag}.png"))
        except Exception:
            return
        self.rects = meta[tag]
        UI_SCALE = int(tag) / 100.0
        self.ok = True

    def piece(self, name):
        if name not in self.cache:
            x, y, w, h = self.rects[name]
            img = tk.PhotoImage(master=self.root, width=w, height=h)
            img.tk.call(img, "copy", self.atlas, "-from", x, y, x + w, y + h)
            self.cache[name] = img
        return self.cache[name]

    def stretch(self, prefix, total):
        """(يسار، وسط ممدود، يمين) بعرض كلي = total بكسل."""
        key = (prefix, total)
        if key not in self.cache:
            L, M, R = self.piece(prefix + "_L"), self.piece(prefix + "_M"), self.piece(prefix + "_R")
            mw = max(1, int(total) - L.width() - R.width())
            mid = tk.PhotoImage(master=self.root, width=mw, height=M.height())
            mid.tk.call(mid, "copy", M, "-zoom", mw, 1)
            self.cache[key] = (L, mid, R)
        return self.cache[key]

    def draw(self, cv, prefix, x, y, total, tags=()):
        L, mid, R = self.stretch(prefix, total)
        return [cv.create_image(x, y, image=L, anchor="nw", tags=tags),
                cv.create_image(x + L.width(), y, image=mid, anchor="nw", tags=tags),
                cv.create_image(x + L.width() + mid.width(), y, image=R, anchor="nw", tags=tags)]

    def restyle(self, cv, items, prefix, total):
        L, mid, R = self.stretch(prefix, total)
        for it, im in zip(items, (L, mid, R)):
            cv.itemconfig(it, image=im)


def px(v):
    return int(round(v * UI_SCALE))


class CanvasText:
    """نص على الـ Canvas بيتعامل زي Label (config/cget) عشان باقي الكود."""

    def __init__(self, app, key):
        self.app, self.key = app, key
        self.value = ""

    def config(self, text=None, fg=None, **kw):
        if text is not None:
            self.value = text if len(text) <= 52 else text[:51] + "…"
            self.app.set_text(self.key, self.value)

    configure = config

    def cget(self, key):
        return self.value


class Capsule:
    """زر كبسولة ناعم الحواف (صورة)، عادي أو أخضر."""

    def __init__(self, app, cy, text, cmd, kind="btn", right=None, left=None, h=34, font="btn"):
        cv, g = app.cv, app.g
        self.app, self.cv, self.cmd, self.kind = app, cv, cmd, kind
        from tkinter import font as tkfont
        tw = tkfont.Font(root=cv, font=app.F[font]).measure(text)
        self.w = tw + px(36 if h >= 30 else 26)
        x0 = (right - self.w) if right is not None else left
        self.x0, self.left = x0, x0
        self.h = px(h)
        y0 = cy - self.h / 2
        fg = A_ON_GREEN if kind in ("btnp", "seg_on") else A_LABEL
        if g.ok:
            self.items = g.draw(cv, "c_" + kind, x0, y0, self.w)
        else:
            self.items = [cv.create_rectangle(x0, y0, x0 + self.w, y0 + self.h,
                                              fill=A_GREEN if kind in ("btnp", "seg_on") else CARD2, outline="")]
        self.label = cv.create_text(x0 + self.w / 2, cy, text=text, fill=fg, font=app.F[font])
        for it in self.items + [self.label]:
            cv.addtag_withtag("btn", it)
            cv.tag_bind(it, "<Button-1>", lambda e: self.cmd())
            cv.tag_bind(it, "<Enter>", lambda e: self._hover(True))
            cv.tag_bind(it, "<Leave>", lambda e: self._hover(False))

    def _hover(self, on):
        self.cv.config(cursor="hand2" if on else "")
        hv = {"btn": "btn_h", "btnp": "btnp_h", "seg": "seg_h"}.get(self.kind)
        if hv and self.app.g.ok:
            self.app.g.restyle(self.cv, self.items, "c_" + (hv if on else self.kind), self.w)

    def set_kind(self, kind):
        if kind == self.kind:
            return
        self.kind = kind
        if self.app.g.ok:
            self.app.g.restyle(self.cv, self.items, "c_" + kind, self.w)
        self.cv.itemconfig(self.label, fill=A_ON_GREEN if kind in ("btnp", "seg_on") else A_LABEL)

    def set_text(self, text):
        self.cv.itemconfig(self.label, text=text)


class Toggle:
    """مفتاح تشغيل/إطفاء على طريقة iOS."""

    def __init__(self, app, x0, cy, value, cmd):
        self.app, self.cv, self.cmd, self.value = app, app.cv, cmd, bool(value)
        self.item = self.cv.create_image(x0, cy, anchor="w", tags=("btn",))
        self.cv.tag_bind(self.item, "<Button-1>", lambda e: self.flip())
        self.cv.tag_bind(self.item, "<Enter>", lambda e: self.cv.config(cursor="hand2"))
        self.cv.tag_bind(self.item, "<Leave>", lambda e: self.cv.config(cursor=""))
        self.draw()

    def draw(self):
        if self.app.g.ok:
            self.cv.itemconfig(self.item, image=self.app.g.piece("tog_on" if self.value else "tog_off"))

    def flip(self):
        self.value = not self.value
        self.draw()
        self.cmd(self.value)

    def set(self, v):
        self.value = bool(v)
        self.draw()


def _png_rgba(w, h, buf):
    """PNG من بايتات RGBA (بايثون صافي)."""
    import zlib
    stride = w * 4
    raw = b"".join(b"\x00" + bytes(buf[y * stride:(y + 1) * stride]) for y in range(h))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


def _hex_rgb(c):
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


class RingRenderer:
    """قوس العداد كصورة ناعمة الحواف (anti-aliased) بدقة الشاشة نفسها.
    منحسب كل بكسل مرة وحدة، وبعدين مع كل حركة منعدّل بس البكسلات اللي تغيّرت."""
    _geo_cache = {}

    def __init__(self, master, r, w, start, sweep, track):
        self.master = master
        self.r, self.w, self.start, self.sweep = r, w, start, sweep
        S = self.S = int(2 * (r + w / 2) + 6)
        key = (S, round(r, 2), round(w, 2), start, sweep)
        geo = RingRenderer._geo_cache.get(key)
        if geo is None:
            geo = self._geometry(S, r, w, start, sweep)
            RingRenderer._geo_cache[key] = geo
        self.px = geo                       # [(p_deg, offset, cov_r, cov_track, arcfac)] مرتبة حسب الزاوية
        self.keys = [g[0] for g in geo]
        self.track = _hex_rgb(track)
        self.buf = bytearray(S * S * 4)
        for p, off, cr, ct, af in geo:
            a = int(cr * ct * 255 + 0.5)
            self.buf[off:off + 4] = bytes((*self.track, a))
        self.colors = None
        self.theta = 0.0
        self.photo = tk.PhotoImage(master=master, data=_png_rgba(S, S, self.buf), format="png")

    @staticmethod
    def _geometry(S, r, w, start, sweep):
        c = S / 2
        r_in, r_out = r - w / 2, r + w / 2
        out = []
        rad = math.pi / 180
        for y in range(S):
            dy = c - (y + 0.5)
            for x in range(S):
                dx = (x + 0.5) - c
                d = math.hypot(dx, dy)
                if d < r_in - 1 or d > r_out + 1:
                    continue
                cr = max(0.0, min(1.0, r_out - d + 0.5)) * max(0.0, min(1.0, d - r_in + 0.5))
                if cr <= 0:
                    continue
                a = math.degrees(math.atan2(dy, dx))
                p = (start - a) % 360
                if p > 360 - 20:
                    p -= 360
                if p < -20 or p > sweep + 20:
                    continue
                af = d * rad                      # كم بكسل بكل درجة عند هالبكسل
                ct = max(0.0, min(1.0, p * af + 0.5)) * max(0.0, min(1.0, (sweep - p) * af + 0.5))
                if ct <= 0:
                    continue
                out.append((p, (y * S + x) * 4, cr, ct, af))
        out.sort()
        return out

    def set_colors(self, color_at):
        """color_at(fraction) → لون (#rrggbb). منخزّن جدول ألوان ناعم (1024 درجة)."""
        lut = [_hex_rgb(color_at(i / 1023)) for i in range(1024)]
        self.colors = [lut[max(0, min(1023, int(p / self.sweep * 1023)))] for p, *_ in self.px]
        self._paint(0, len(self.px))

    def _paint(self, i0, i1):
        th, tr, buf, cols = self.theta, self.track, self.buf, self.colors
        for k in range(i0, i1):
            p, off, cr, ct, af = self.px[k]
            f = max(0.0, min(1.0, (th - p) * af + 0.5)) * max(0.0, min(1.0, p * af + 0.5)) if th > 0 else 0.0
            if f <= 0:
                buf[off:off + 4] = bytes((tr[0], tr[1], tr[2], int(cr * ct * 255 + 0.5)))
            else:
                cc = cols[k]
                if f >= 1:
                    rgb = cc
                else:
                    rgb = tuple(int(tr[j] + (cc[j] - tr[j]) * f + 0.5) for j in range(3))
                buf[off:off + 4] = bytes((rgb[0], rgb[1], rgb[2], int(cr * max(ct, f) * 255 + 0.5)))

    def set_theta(self, theta):
        """theta = كم درجة من القوس ملوّنة."""
        if self.colors is None or abs(theta - self.theta) < 0.04:
            return False
        import bisect
        lo, hi = min(theta, self.theta) - 2.5, max(theta, self.theta) + 2.5
        i0, i1 = bisect.bisect_left(self.keys, lo), bisect.bisect_right(self.keys, hi)
        self.theta = theta
        self._paint(i0, i1)
        self.photo.configure(data=_png_rgba(self.S, self.S, self.buf), format="png")
        return True


def _disc_photo(master, d, color="#ffffff"):
    """دائرة صغيرة ناعمة الحواف (رأس المؤشر)."""
    S = int(d + 4)
    c = S / 2
    rgb = _hex_rgb(color)
    buf = bytearray(S * S * 4)
    for y in range(S):
        for x in range(S):
            sub = 0
            for sy in (0.25, 0.75):
                for sx in (0.25, 0.75):
                    if math.hypot(x + sx - c, y + sy - c) <= d / 2:
                        sub += 1
            if sub:
                buf[(y * S + x) * 4:(y * S + x) * 4 + 4] = bytes((*rgb, int(sub / 4 * 255)))
    return tk.PhotoImage(master=master, data=_png_rgba(S, S, buf), format="png")


class GlassGauge:
    """العداد: أخضر لحد 60 واط، وبعدها بيتدرّج لأصفر وبرتقالي وأحمر.
    مرسوم كصورة ناعمة الحواف بدقة الشاشة، والتدرّج مستمر بدون قطع."""
    START, SWEEP = 225, 270

    def __init__(self, app, cx, cy, size):
        self.app = app
        c = self.c = app.cv
        self.cx, self.cy, self.size = cx, cy, size
        self.r = size / 2 - px(10)
        w = max(px(10), int(size * 0.07))
        self.ring = RingRenderer(app.root, self.r, w, self.START, self.SWEEP, A_TRACK)
        self.ring_item = c.create_image(cx, cy, image=self.ring.photo)
        d = max(px(8), self.size * 0.05)
        self.dot_img = _disc_photo(app.root, d)
        self.dot = c.create_image(0, 0, image=self.dot_img)
        self.value = c.create_text(cx, cy - px(6), text="0", fill=A_LABEL, font=app.F["gauge"], tags=("sel",))
        c.create_text(cx, cy + px(28), text=L_("واط", "W"), fill=A_SECOND, font=app.F["gauge_unit"])
        self.max_lbl = c.create_text(cx + self.r * 0.62, cy + self.r * 0.86, text="", fill=A_TERT, font=app.F["foot"])
        c.create_text(cx - self.r * 0.62, cy + self.r * 0.86, text="0", fill=A_TERT, font=app.F["foot"])
        self.shown = 0.0
        self.scale_max = 60
        self._colored_max = None
        c.itemconfig(self.max_lbl, text=str(self.scale_max))
        self._place_dot(0.0)

    def _recolor(self):
        m = self.scale_max
        self.ring.set_colors(lambda f: watt_color(f * m))
        self.ring.photo.configure(data=_png_rgba(self.ring.S, self.ring.S, self.ring.buf), format="png")
        self._colored_max = m

    def _place_dot(self, ext):
        a = math.radians(self.START - ext)
        x, y = self.cx + self.r * math.cos(a), self.cy - self.r * math.sin(a)
        self.c.coords(self.dot, x, y)

    def update(self, target):
        new_max = nice_max(max(target, 30))
        if new_max != self.scale_max and (new_max > self.scale_max or target < self.scale_max * 0.25):
            self.scale_max = new_max
            self.c.itemconfig(self.max_lbl, text=str(self.scale_max))
        if self._colored_max != self.scale_max:
            self._recolor()
        self.shown += (target - self.shown) * 0.18
        frac = max(0.0, min(self.shown / self.scale_max, 1.0))
        ext = self.SWEEP * frac
        if self.ring.set_theta(ext):
            self._place_dot(ext)
        elif ext < 0.04:
            self._place_dot(0.0)
        if self.value not in self.app._sel_ids():
            self.c.itemconfig(self.value, text=f"{self.shown:.0f}" if self.shown >= 10 else f"{self.shown:.1f}")


def grab_widget(w):
    """صورة لِما هو ظاهر على الويدجت الآن (PhotoImage عادية بدون شفافية) — للأنيميشن الخفيف."""
    W, H = w.winfo_width(), w.winfo_height()
    if W < 2 or H < 2:
        return None
    try:
        if IS_WIN:
            u, g = ctypes.windll.user32, ctypes.windll.gdi32
            HANDLE, HDC = wintypes.HANDLE, wintypes.HDC
            u.GetDC.restype = HDC
            u.GetDC.argtypes = [wintypes.HWND]
            u.ReleaseDC.argtypes = [wintypes.HWND, HDC]
            g.CreateCompatibleDC.restype = HDC
            g.CreateCompatibleDC.argtypes = [HDC]
            g.CreateCompatibleBitmap.restype = HANDLE
            g.CreateCompatibleBitmap.argtypes = [HDC, ctypes.c_int, ctypes.c_int]
            g.SelectObject.restype = HANDLE
            g.SelectObject.argtypes = [HDC, HANDLE]
            g.BitBlt.argtypes = [HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
            g.GetDIBits.argtypes = [HDC, HANDLE, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                    ctypes.c_void_p, wintypes.UINT]
            g.DeleteObject.argtypes = [HANDLE]
            g.DeleteDC.argtypes = [HDC]

            class BIH(ctypes.Structure):
                _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                            ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                            ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                            ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]
            hwnd = wintypes.HWND(w.winfo_id())
            hdc = u.GetDC(hwnd)
            mdc = g.CreateCompatibleDC(hdc)
            hbm = g.CreateCompatibleBitmap(hdc, W, H)
            old = g.SelectObject(mdc, hbm)
            g.BitBlt(mdc, 0, 0, W, H, hdc, 0, 0, 0x00CC0020)
            bih = BIH(ctypes.sizeof(BIH), W, -H, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = (ctypes.c_ubyte * (W * H * 4))()
            g.SelectObject(mdc, old)
            got = g.GetDIBits(mdc, hbm, 0, H, buf, ctypes.byref(bih), 0)
            g.DeleteObject(hbm)
            g.DeleteDC(mdc)
            u.ReleaseDC(hwnd, hdc)
            if got != H:
                return None
            raw = bytes(buf)
            rgb = bytearray(W * H * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
            data = b"P6 %d %d 255\n" % (W, H) + bytes(rgb)
        else:
            import subprocess
            data = subprocess.run(["import", "-window", str(w.winfo_id()), "ppm:-"],
                                  capture_output=True, timeout=5).stdout
            if not data:
                return None
        return tk.PhotoImage(master=w, data=data, format="PPM")
    except Exception:
        return None


def crop_photo(src, master, y0, y1, w=None):
    w = w or src.width()
    y0, y1 = max(0, int(y0)), min(src.height(), int(y1))
    if y1 - y0 < 1:
        return None
    out = tk.PhotoImage(master=master, width=w, height=y1 - y0)
    out.tk.call(out, "copy", src, "-from", 0, y0, w, y1)
    return out


def glass_layout(Wc, advanced=True):
    """أماكن اللوحات (من اليمين لليسار؛ بالإنجليزي بتنقلب بالمراية وقت الرسم).
    العرض الأساسي فيه الضروري بس، والخيارات المتقدمة بتضيف الباقي."""
    m, gap = 28, 12
    inner = Wc - 2 * m
    hero_w = round(inner * 0.495)
    tw = (inner - hero_w - gap - gap) / 2
    L = {
        "hero": (Wc - m - hero_w, 100, hero_w, 224, "hero"),
        "t_today": (m + tw + gap, 100, tw, 106, "tile"), "t_month": (m, 100, tw, 106, "tile"),
        "t_rate": (m + tw + gap, 218, tw, 106, "tile"), "t_fore": (m, 218, tw, 106, "tile"),
    }
    y = 340
    if advanced:
        L["apps"] = (m, 340, inner, 60, "apps")
        L["proj"] = (m, 414, inner, 132, "proj")
        bw = (inner - 2 * gap) / 3
        L["sav"] = (m, 560, bw, 150, "low")
        L["lim"] = (m + bw + gap, 560, bw, 150, "low")
        L["ses"] = (m + 2 * (bw + gap), 560, bw, 150, "low")
        y = 724
    L["sum"] = (m, y, inner, 48, "sum")
    Y = {"buttons": y + 48 + 40, "footer": y + 48 + 84, "footer2": y + 48 + 104}
    Y["content_h"] = Y["footer2"] + 28
    return L, Y


ADV_PANELS = {"apps", "proj", "sav", "lim", "ses"}
MIRROR_ANCHOR = {"ne": "nw", "nw": "ne", "e": "w", "w": "e", "se": "sw", "sw": "se"}
RESTART_FLAG = os.path.join(APP_DIR, "restart.request")


class App:
    def __init__(self, meter, minimized=False):
        global LANG
        import queue
        self.meter = meter
        self.cfg = meter.cfg
        self.queue = queue.Queue()
        self.saver = Saver()
        self.high_since = None
        self.high = False
        self.last_high_note = 0
        self.hidden_note_shown = False
        self.reporting = False
        self.last_report_check = 0
        self.eff_on = False
        self.dimmed = False
        self.last_ac = None
        self.animating = False
        self.status = CanvasText(self, "status")
        LANG = "en" if self.cfg.get("language") == "en" else "ar"
        apply_theme(self.cfg.get("theme", "dark"))
        set_currency(self.cfg.get("currency", "ILS"))
        try:
            self.proj_hours = max(1, min(24, int(self.cfg.get("projection_hours", 24))))
        except (TypeError, ValueError):
            self.proj_hours = 24

        root = self.root = tk.Tk()
        detect_scale(root)
        pick_font(root)
        set_app_icon(root)
        root.title(L_("PowerMeter — عدّاد الكهرباء", "PowerMeter — Power meter"))
        self.g = Glass(root, CURRENT_THEME)
        self.F = glass_fonts(root)
        self.advanced = bool(self.cfg.get("advanced_view", False))
        self.L = None
        self.x0 = self.yo = 0.0
        self.Wc = CONTENT_W
        sw = root.winfo_screenwidth()
        root.minsize(min(px(MIN_W), int(sw * 0.96)), px(MIN_H))
        self.fit_window(first=True)
        root.configure(bg=A_BG)
        self.cv = tk.Canvas(root, highlightthickness=0, bd=0, bg=A_BG, yscrollincrement=px(24))
        self.cv.pack(fill="both", expand=True)
        root.bind_all("<MouseWheel>", self._wheel)
        self._size = None
        self._resize_job = None
        self.cv.bind("<Configure>", self._on_resize)
        self._setup_selection()

        self.tracker = AppTracker(meter)
        threading.Thread(target=self.tracker.run_forever, daemon=True).start()

        self.tray = Tray(self)
        root.protocol("WM_DELETE_WINDOW", self.hide)
        root.update_idletasks()
        self.build()
        if minimized:
            if self.tray.ok:
                root.withdraw()
            else:
                root.iconify()
        self.slow_tick()
        self.anim_tick()
        self.poll_queue()

    # ---------- إحداثيات: التصميم من اليمين لليسار، وبالإنجليزي مراية
    @property
    def rtl(self):
        return LANG != "en"

    def mx(self, x):
        return x if self.rtl else self.Wc - x

    def X(self, x):
        return px(self.mx(x) + self.x0)

    def YY(self, y):
        return px(y + self.yo)

    def rect_x(self, x0, x1):
        """أول بكسل يسار لمستطيل من x0 لـ x1 (بإحداثيات التصميم)."""
        return px((x0 if self.rtl else self.Wc - x1) + self.x0)

    def dtext(self, x, y, text, anchor="ne", font="body", fill=None, tags=()):
        if not self.rtl:
            anchor = MIRROR_ANCHOR.get(anchor, anchor)
        return self.cv.create_text(self.X(x), self.YY(y), text=ltr_numbers(text), anchor=anchor,
                                   font=self.F[font], fill=fill or A_SECOND, tags=tuple(tags) + ("sel",))

    def cap(self, y, text, cmd, kind="btn", right=None, left=None, h=34, font="btn"):
        """زر كبسولة بإحداثيات التصميم. بيرجّع (الزر، يسار، يمين) بإحداثيات التصميم."""
        from tkinter import font as tkfont
        wl = (tkfont.Font(root=self.cv, font=self.F[font]).measure(text) + px(36 if h >= 30 else 26)) / UI_SCALE
        dx0 = (right - wl) if right is not None else left
        b = Capsule(self, self.YY(y), text, cmd, kind, left=self.rect_x(dx0, dx0 + wl), h=h, font=font)
        return b, dx0, dx0 + wl

    def content_height(self):
        return glass_layout(CONTENT_W, self.advanced)[1]["content_h"]

    # ---------- البناء (بيتعاد كل ما تتغيّر قياسات النافذة)
    def _on_resize(self, e):
        size = (e.width, e.height)
        if size == self._size or self.animating:
            return
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(120, self.build)

    def build(self, force_h=None):
        cv, g, F = self.cv, self.g, self.F
        Wp = max(cv.winfo_width(), 200)
        Hp = force_h or max(cv.winfo_height(), 200)
        self._size = (cv.winfo_width(), cv.winfo_height())
        cv.delete("all")
        self._sel = []
        cv.configure(bg=A_BG)
        Wl, Hl = Wp / UI_SCALE, Hp / UI_SCALE
        Wc = max(min(Wl, CONTENT_W), MIN_W)
        L, Y = glass_layout(Wc, self.advanced)
        ch = Y["content_h"]
        self.Wc, self.L, self.Ylay = Wc, L, Y
        self.x0 = max(0.0, (Wl - Wc) / 2)
        self.yo = max(0.0, (Hl - ch) / 2)
        self.T = T = {}
        self._usage_t = 0
        cv.configure(scrollregion=(0, 0, Wp, max(Hp, px(ch))))
        if px(ch) <= Hp:
            cv.yview_moveto(0)
        from tkinter import font as tkfont

        def text(key, x, y, anchor="ne", font="body", fill=None, value="", tags=()):
            T[key] = self.dtext(x, y, value, anchor, font, fill, tags)
            return T[key]

        if g.ok:
            cv.create_image(0, 0, image=g.bg, anchor="nw", tags="bg")
            for name, (x, y, w, h, kind) in L.items():
                g.draw(cv, "p_" + kind, self.rect_x(x, x + w) - px(PANEL_PAD), self.YY(y - PANEL_PAD),
                       px(w + 2 * PANEL_PAD),
                       tags=("adv",) if name in ADV_PANELS else (("low",) if name == "sum" else ()))
        else:
            for name, (x, y, w, h, kind) in L.items():
                cv.create_rectangle(self.rect_x(x, x + w), self.YY(y), self.rect_x(x, x + w) + px(w),
                                    self.YY(y + h), fill=CARD, outline=BORDER)
        R = Wc - 28

        # ---------- العنوان + الإصدار
        title = L_("عدّاد الكهرباء", "Power Meter")
        text("title", R, 26, "ne", "title", A_LABEL, title)
        tw = tkfont.Font(root=cv, font=F["title"]).measure(title) / UI_SCALE
        vt = "Version 1"
        vw = (tkfont.Font(root=cv, font=F["foot"]).measure(vt) + px(20)) / UI_SCALE
        vx1 = R - tw - 14
        if g.ok:
            g.draw(cv, "c_seg", self.rect_x(vx1 - vw, vx1), self.YY(40) - px(14), px(vw))
        cv.create_text(self.X(vx1 - vw / 2), self.YY(40), text=vt, font=F["foot"], fill=A_SECOND)
        # نافذة صغيرة جنب العنوان: كم بيستهلك البرنامج من الرام والمعالج
        uw = (tkfont.Font(root=cv, font=F["foot"]).measure("RAM 888 MB  •  CPU 88.8%") + px(24)) / UI_SCALE
        ux1 = vx1 - vw - 8
        if g.ok:
            g.draw(cv, "c_seg", self.rect_x(ux1 - uw, ux1), self.YY(40) - px(14), px(uw))
        T["usage"] = cv.create_text(self.X(ux1 - uw / 2), self.YY(40), text="", font=F["foot"], fill=A_SECOND)
        text("date", R, 66, "ne", "body", A_SECOND)

        # ---------- مفتاح اللغة + مفتاح فاتح/داكن + حالة الشاحن
        x = 28
        x = self.segswitch(x, 46, [("light", L_("فاتح", "Light")), ("dark", L_("داكن", "Dark"))],
                           CURRENT_THEME, self.set_theme)
        x = self.segswitch(x + 10, 46, [("ar", "عربي"), ("en", "English")], LANG, self.set_lang)
        self.pill_x = x + 10
        self.pill = None
        self.pill_dot = cv.create_oval(0, 0, 0, 0, fill=A_GREEN, outline="")
        T["mode"] = cv.create_text(0, 0, text="", anchor="w", font=F["btn"], fill=A_LABEL)
        self._pill_key = None

        # ---------- الاستهلاك الآن
        x, y, w, h, _ = L["hero"]
        self.gauge = GlassGauge(self, self.X(x + 128), self.YY(y + 116), px(196))
        text("cur_cap", x + w - 26, y + 22, "ne", "cap", A_SECOND, L_("الاستهلاك الآن", "Power now"))
        text("cur_val", x + w - 26, y + 44, "ne", "hero", A_GREEN)
        text("cur_1", x + w - 26, y + 112, "ne", "body", A_SECOND)
        text("cur_2", x + w - 26, y + 140, "ne", "body", A_SECOND)
        text("cur_3", x + w - 26, y + 166, "ne", "body", A_SECOND)
        text("cur_4", x + w - 26, y + 192, "ne", "foot", A_TERT)

        # ---------- البطاقات الصغيرة
        for key, cap in (("t_today", L_("اليوم", "Today")), ("t_month", L_("هذا الشهر", "This month")),
                         ("t_rate", L_("معدّل التكلفة", "Cost rate")),
                         ("t_fore", L_("توقّع نهاية الشهر", "Month-end forecast"))):
            x, y, w, h, _ = L[key]
            text(key + "_cap", x + w - 20, y + 16, "ne", "cap", A_SECOND, cap)
            text(key + "_val", x + w - 20, y + 36, "ne", "value", A_LABEL)
            text(key + "_s1", x + w - 20, y + 78, "ne", "foot", A_TERT)
            text(key + "_s2", x + 20, y + 78, "nw", "foot", A_TERT)

        self._chips_key, self.seg, self.lim_btns, self.lim_fill = None, [], [], []
        self.lim_fill_key = None
        self.apps_area = None
        self.b_eff = self.b_dim = None
        first_adv = cv.create_line(0, 0, 0, 0)
        if self.advanced:
            # ---------- البرامج الآن
            x, y, w, h, _ = L["apps"]
            cap_t = L_("البرامج المستهلِكة للكهرباء الآن", "Apps using power now")
            text("apps_cap", x + w - 20, y + h / 2, "e", "cap", A_SECOND, cap_t)
            cap_w = tkfont.Font(root=cv, font=F["cap"]).measure(cap_t) / UI_SCALE
            _, _, ab_r = self.cap(y + h / 2, L_("كل البرامج  ←", "All apps  →"), lambda: AppsWindow(self), left=x + 18)
            self.apps_area = (x + w - 20 - cap_w - 26, ab_r + 18, y + h / 2)

            # ---------- التوقعات + ساعات الكهرباء
            x, y, w, h, _ = L["proj"]
            text("proj_title", x + w - 20, y + 24, "e", "cap", A_SECOND)
            sx = x + 18
            for label, hh in ((L_("أخرى…", "Other…"), 0), (L_("6 ساعات", "6 h"), 6),
                              (L_("8 ساعات", "8 h"), 8), (L_("24 ساعة", "24 h"), 24)):
                cmd = (lambda v=hh: self.set_proj_hours(v)) if hh else (lambda: self.pick_hours(0))
                b, _, r = self.cap(y + 24, label, cmd, "seg", left=sx, h=28)
                self.seg.append((hh, b, label))
                sx = r + 8
            for i, (cap_s, color, kind) in enumerate(((L_("في الساعة", "Per hour"), A_YELLOW, "hour"),
                                                      (L_("في اليوم", "Per day"), A_CYAN, "day"),
                                                      (L_("في الأسبوع", "Per week"), A_LABEL, "week"),
                                                      (L_("في الشهر", "Per month"), A_GREEN, "month"))):
                cxp = x + w * (3 - i + 0.5) / 4
                text(f"pv_{kind}", cxp, y + 76, "center", "proj", color, "-")
                text(f"pc_{kind}", cxp, y + 108, "center", "foot", A_TERT, cap_s)
                if i < 3:
                    lx = x + w * (3 - i) / 4
                    cv.create_line(self.X(lx), self.YY(y + 58), self.X(lx), self.YY(y + 118), fill=A_SEP)

            # ---------- منذ أول تشغيل
            x, y, w, h, _ = L["ses"]
            text("ses_cap", x + w - 20, y + 18, "ne", "cap", A_SECOND, L_("منذ أول تشغيل", "Since first run"))
            text("ses_val", x + w - 20, y + 38, "ne", "value", A_LABEL)
            text("ses_s1", x + w - 20, y + 80, "ne", "foot", A_TERT)
            text("ses_s2", x + w - 20, y + 100, "ne", "foot", A_TERT)
            self.cap(y + 40, L_("↺  إعادة الضبط", "↺  Reset"), self.reset, left=x + 18)

            # ---------- الحد الشهري
            x, y, w, h, _ = L["lim"]
            text("lim_cap", x + w - 20, y + 18, "ne", "cap", A_SECOND)
            text("lim_val", x + w - 20, y + 38, "ne", "value", A_LABEL)
            self.lim_geo = (x + 20, x + w - 20, y + 84)
            if g.ok:
                g.draw(cv, "c_bar", self.rect_x(x + 20, x + w - 20), self.YY(y + 84), px(w - 40))
            rx = x + w - 20
            for v in (100, 200, 300, 0):
                label = f"{v} {SYM}" if v else L_("أخرى…", "Other…")
                cmd = (lambda vv=v: self.set_limit(vv)) if v else (lambda: self.pick_limit())
                b, l_, _ = self.cap(y + 122, label, cmd, "seg", right=rx, h=26)
                self.lim_btns.append((v, b))
                rx = l_ - 6

            # ---------- وضع التوفير
            x, y, w, h, _ = L["sav"]
            text("sav_cap", x + w - 20, y + 18, "ne", "cap", A_SECOND, L_("وضع التوفير", "Power saving"))
            text("sav_title", x + w - 20, y + 42, "ne", "head", A_GREEN)
            text("sav_sub", x + w - 20, y + 70, "ne", "foot", A_TERT)
            self.b_eff, l_, _ = self.cap(y + h - 26, L_("تفعيل التوفير", "Turn on saver"), self.toggle_efficiency,
                                         "btnp", right=x + w - 20)
            self.b_dim, _, _ = self.cap(y + h - 26, L_("تخفيف الإضاءة", "Dim screen"), self.toggle_dim, right=l_ - 10)
        last_adv = cv.create_line(0, 0, 0, 0)
        for it in range(int(first_adv), int(last_adv) + 1):
            cv.addtag_withtag("adv", it)

        # ---------- ملخص الشهر
        x, y, w, h, _ = L["sum"]
        self.sum_geo = (x + 20, x + w - 20, y + h / 2)
        self._sum_key = None

        # ---------- الأزرار
        by = Y["buttons"]
        _, l_, _ = self.cap(by, L_("الإحصائيات", "Statistics"), lambda: StatsWindow(self), "btnp", right=R)
        _, l_, _ = self.cap(by, L_("تقرير PDF", "PDF report"), lambda: PdfDialog(self), right=l_ - 10)
        _, l_, _ = self.cap(by, L_("⚙  الإعدادات", "⚙  Settings"), lambda: SettingsDialog(self), right=l_ - 10)
        if self.advanced:
            _, l_, _ = self.cap(by, L_("التقارير اليومية", "Daily reports"),
                                lambda: open_folder(reports_dir(self.cfg)), right=l_ - 10)
        self.cap(by, L_("إخفاء الخيارات المتقدمة  ▴", "Hide advanced  ▴") if self.advanced
                 else L_("خيارات متقدمة  ▾", "Advanced  ▾"), self.toggle_advanced, right=l_ - 10)
        self.auto_toggle = Toggle(self, self.rect_x(28, 72), self.YY(by), autostart_enabled(), self.toggle_auto)
        text("auto_lbl", 82, by, "w", "body", A_SECOND, L_("التشغيل مع بدء الجهاز", "Start with Windows"))
        if self.advanced:
            text("status", 270, by, "w", "foot", A_TERT, self.status.value)

        # ---------- الحقوق: الاسم بالأزرق وبيفتح الإنستغرام
        fy = self.YY(Y["footer"])
        f = tkfont.Font(root=cv, font=F["foot"])
        link_font = tkfont.Font(root=cv, font=F["foot"])
        link_font.configure(weight="bold")
        self._link_font = link_font
        parts = [("Created by ", A_TERT, f, None), ("Osama Sidr", A_BLUE, link_font, "link"),
                 ("  ", A_TERT, f, None), ("♥", A_RED, f, None)]
        cv.create_text(Wp / 2, self.YY(Y["footer2"]), text="Powered by Claude", font=F["foot"], fill=A_TERT)
        total = sum(ff.measure(t) for t, _, ff, _ in parts)
        fx = Wp / 2 - total / 2
        for t, col, ff, tag in parts:
            it = cv.create_text(fx, fy, text=t, anchor="w", font=ff, fill=col)
            if tag == "link":
                self.link_item = it
                cv.addtag_withtag("btn", it)
                cv.tag_bind(it, "<Button-1>", lambda e: self.open_instagram())
                cv.tag_bind(it, "<Enter>", lambda e: (cv.config(cursor="hand2"), cv.itemconfig(self.link_item, fill=A_BLUE_H)))
                cv.tag_bind(it, "<Leave>", lambda e: (cv.config(cursor=""), cv.itemconfig(self.link_item, fill=A_BLUE)))
            fx += ff.measure(t)

        for it in cv.find_all():
            if it < first_adv:
                tg = cv.gettags(it)
                if not ({"bg", "adv", "low"} & set(tg)):
                    cv.addtag_withtag("top", it)
            elif it > last_adv:
                cv.addtag_withtag("low", it)
        try:
            if self.advanced:
                self.set_proj_hours(self.proj_hours, save=False)
            self.refresh()
        except Exception:
            log_error()

    def segswitch(self, x, y, options, current, cmd):
        """مفتاح بخيارين (زي فاتح | داكن): الخيار المختار بكبسولة جوّا المسار."""
        from tkinter import font as tkfont
        cv, g, F = self.cv, self.g, self.F
        f = tkfont.Font(root=cv, font=F["btn"])
        widths = [(f.measure(lbl) + px(28)) / UI_SCALE for _, lbl in options]
        total = sum(widths) + 6
        if g.ok:
            g.draw(cv, "c_tgl", self.rect_x(x, x + total), self.YY(y) - px(17), px(total))
        # بالتصميم: الخيار الأول على اليمين
        cur = x + total - 3
        for (key, lbl), w in zip(options, widths):
            sx0, sx1 = cur - w, cur
            on = key == current
            if on and g.ok:
                g.draw(cv, "c_tgl_on", self.rect_x(sx0, sx1), self.YY(y) - px(14), px(w))
            it = cv.create_text(self.X((sx0 + sx1) / 2), self.YY(y), text=lbl, font=F["btn"],
                                fill=A_KNOB_TXT if on else A_SECOND)
            hit = cv.create_rectangle(self.rect_x(sx0, sx1), self.YY(y) - px(15), self.rect_x(sx0, sx1) + px(w),
                                      self.YY(y) + px(15), outline="", fill="")
            for item in (it, hit):
                cv.addtag_withtag("btn", item)
                cv.tag_bind(item, "<Button-1>", lambda e, k=key: cmd(k))
                cv.tag_bind(item, "<Enter>", lambda e: cv.config(cursor="hand2"))
                cv.tag_bind(item, "<Leave>", lambda e: cv.config(cursor=""))
            cur = sx0
        return x + total

    def set_theme(self, name):
        if name == CURRENT_THEME:
            return
        apply_theme(name)
        self._save_cfg(theme=name)
        self.g = Glass(self.root, CURRENT_THEME)
        self.root.configure(bg=A_BG)
        self.build()

    def set_lang(self, lang):
        global LANG
        if lang == LANG:
            return
        LANG = lang
        self._save_cfg(language=lang)
        self.root.title(L_("PowerMeter — عدّاد الكهرباء", "PowerMeter — Power meter"))
        self.build()

    def open_instagram(self):
        import webbrowser
        try:
            webbrowser.open(INSTAGRAM_URL)
        except Exception:
            pass

    # ---------- الخيارات المتقدمة بأنيميشن ناعم
    # اللوحات المتقدمة بتنزلق من تحت لوحة العداد زي الدرج، والملخص والأزرار بينزلوا معها.
    # النافذة بتتغيّر مرة وحدة بس (أول الفتح أو آخر الإغلاق)، فالحركة ما بتقطّع.
    ADV_ANIM_MS = 340

    def _animate(self, ms, step, done=None):
        start = time.perf_counter()

        def tick():
            t = min(1.0, (time.perf_counter() - start) * 1000 / ms)
            e = 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2      # ease-in-out
            step(e)
            if t < 1:
                self.root.after(7, tick)
            elif done:
                done()
        tick()

    def _make_mask(self, boundary):
        """نسخة من الخلفية فوق اللوحات المتقدمة وتحت العدّاد: بتخبّيها وهي طالعة لفوق."""
        cv, g = self.cv, self.g
        if not g.ok or boundary <= 0:
            return
        w = min(max(cv.winfo_width(), 1), g.bg.width())
        h = min(int(boundary), g.bg.height())
        self._mask_img = tk.PhotoImage(master=self.root, width=w, height=h)
        self._mask_img.tk.call(self._mask_img, "copy", g.bg, "-from", 0, 0, w, h)
        cv.create_image(0, 0, image=self._mask_img, anchor="nw", tags=("mask",))
        cv.tag_raise("adv", "bg")
        cv.tag_raise("mask", "adv")

    def toggle_advanced(self):
        if self.animating:
            return
        try:
            if self._toggle_snapshot():
                return
        except Exception:
            log_error()
            self.animating = False
        self._toggle_items()

    def _toggle_snapshot(self):
        """الأنيميشن الخفيف: منصوّر النافذة ومنحرّك 3 صور مسطّحة بدل عشرات طبقات الزجاج،
        فبتطلع الحركة ناعمة حتى على شاشة 2K."""
        root, cv, g = self.root, self.cv, self.g
        if not g.ok:
            return False
        try:
            zoomed = root.state() == "zoomed"
        except Exception:
            zoomed = False
        opening = not self.advanced
        ckey = (cv.winfo_width(), CURRENT_THEME, LANG)
        if opening and (getattr(self, "_adv_cache", None) is None or self._adv_cache[0] != ckey):
            return False                      # أول فتح: ما عنا صورة للوحات المتقدمة لسا
        cv.yview_moveto(0)
        root.update_idletasks()
        shot = grab_widget(cv)
        if shot is None:
            return False
        sh = root.winfo_screenheight()
        W, H = cv.winfo_width(), cv.winfo_height()
        L_new, Y_new = glass_layout(self.Wc, opening)
        ch_new = Y_new["content_h"]
        win_h = H if zoomed else min(px(ch_new), int(sh * 0.88))
        yo_old, yo_new = self.yo, max(0.0, (win_h / UI_SCALE - ch_new) / 2)
        hero = self.L["hero"]
        hero_b = hero[1] + hero[3] + 8
        sum_old, sum_new = self.L["sum"][1], L_new["sum"][1]
        b_old = px(yo_old + hero_b)
        s_old = px(yo_old + sum_old) - px(8)
        top_img = crop_photo(shot, root, 0, b_old)
        low_img = crop_photo(shot, root, s_old, H)
        top_end = px(yo_new - yo_old)
        if opening:
            adv_img = self._adv_cache[1]
            adv_end = px(yo_new + hero_b)
            adv_start = b_old - adv_img.height()
        else:
            adv_img = crop_photo(shot, root, b_old, s_old)
            self._adv_cache = (ckey, adv_img)
            adv_start = b_old
            adv_end = top_end + b_old - (adv_img.height() if adv_img else 0)
        low_end = px(yo_new + sum_new) - px(8)
        if top_img is None or low_img is None or adv_img is None:
            return False

        self.animating = True
        self.advanced = opening
        self._save_cfg(advanced_view=opening)
        if opening and not zoomed:
            top = root.winfo_y()
            if top + win_h > sh - px(48):
                top = max(0, sh - px(48) - win_h)
            root.geometry(f"{root.winfo_width()}x{win_h}+{root.winfo_x()}+{top}")
        cv.delete("all")
        self._sel = []
        cv.create_image(0, 0, image=g.bg, anchor="nw")
        it_adv = cv.create_image(0, adv_start, image=adv_img, anchor="nw")
        cover_img = crop_photo(g.bg, root, 0, top_end, W) if top_end > 0 else None
        if cover_img:
            cv.create_image(0, 0, image=cover_img, anchor="nw")
        it_low = cv.create_image(0, s_old, image=low_img, anchor="nw")
        it_top = cv.create_image(0, 0, image=top_img, anchor="nw")
        self._anim_imgs = (shot, top_img, low_img, adv_img, cover_img)
        moves = ((it_top, 0, top_end), (it_adv, adv_start, adv_end), (it_low, s_old, low_end))

        def step(e):
            for it, a, b in moves:
                cv.coords(it, 0, round(a + (b - a) * e))

        def done():
            if not opening and not zoomed:
                root.geometry(f"{root.winfo_width()}x{win_h}")
                root.update_idletasks()
            self.build(force_h=win_h)
            self._anim_imgs = None
            self._size = (cv.winfo_width(), cv.winfo_height())
            root.after(120, lambda: setattr(self, "animating", False))
        self._animate(self.ADV_ANIM_MS, step, done)
        return True

    def _cache_adv(self):
        """بعد أول فتح منحفظ صورة اللوحات المتقدمة، فالمرات الجاية بتتحرك بالطريقة الخفيفة."""
        try:
            if not self.advanced or self.animating:
                return
            shot = grab_widget(self.cv)
            if shot is None:
                return
            hero = self.L["hero"]
            b = px(self.yo + hero[1] + hero[3] + 8)
            s_ = px(self.yo + self.L["sum"][1]) - px(8)
            img = crop_photo(shot, self.root, b, s_)
            if img is not None:
                self._adv_cache = ((self.cv.winfo_width(), CURRENT_THEME, LANG), img)
        except Exception:
            pass

    def _toggle_items(self):
        root, cv = self.root, self.cv
        try:
            zoomed = root.state() == "zoomed"
        except Exception:
            zoomed = False
        sh = root.winfo_screenheight()
        Wc = self.Wc
        opening = not self.advanced
        L_new, Y_new = glass_layout(Wc, opening)
        ch_new = Y_new["content_h"]
        if zoomed:
            win_h = cv.winfo_height()
        else:
            win_h = min(px(ch_new), int(sh * 0.88))
        yo_old = self.yo
        sum_old = self.L["sum"][1]
        sum_new = L_new["sum"][1]
        yo_new = max(0.0, (win_h / UI_SCALE - ch_new) / 2)
        drawer = abs(sum_new - sum_old) + 60            # كم بتنزلق اللوحات المتقدمة
        self.animating = True
        hero = self.L["hero"]

        if opening:
            self.advanced = True
            self._save_cfg(advanced_view=True)
            if not zoomed:
                top = root.winfo_y()
                if top + win_h > sh - px(48):
                    top = max(0, sh - px(48) - win_h)
                root.geometry(f"{root.winfo_width()}x{win_h}+{root.winfo_x()}+{top}")
            self.build(force_h=win_h)
            off = {"top": px(yo_old - yo_new),
                   "low": px((yo_old + sum_old) - (yo_new + sum_new)),
                   "adv": px(yo_old - yo_new) - px(drawer)}
            cur = dict(off)
            for tag, d in off.items():
                cv.move(tag, 0, d)
            self._make_mask(min(self.YY(hero[1] + hero[3]) + off["top"], self.YY(hero[1] + hero[3])) + px(2))

            def step(e):
                for tag, d in off.items():
                    target = d * (1 - e)
                    if target != cur[tag]:
                        cv.move(tag, 0, target - cur[tag])
                        cur[tag] = target

            def done():
                cv.delete("mask")
                self._mask_img = None
                self._size = (cv.winfo_width(), cv.winfo_height())
                self.animating = False
                root.after(300, self._cache_adv)
            self._animate(self.ADV_ANIM_MS, step, done)
            return

        # إغلاق: اللوحات بتطلع لفوق تحت العدّاد، وبعدين النافذة بتصغر مرة وحدة
        off = {"top": px(yo_new - yo_old),
               "low": px((yo_new + sum_new) - (yo_old + sum_old)),
               "adv": px(yo_new - yo_old) - px(drawer)}
        cur = {k: 0.0 for k in off}
        self._make_mask(min(self.YY(hero[1] + hero[3]), self.YY(hero[1] + hero[3]) + off["top"]) + px(2))

        def step(e):
            for tag, d in off.items():
                target = d * e
                if target != cur[tag]:
                    cv.move(tag, 0, target - cur[tag])
                    cur[tag] = target

        def done():
            self.advanced = False
            self._save_cfg(advanced_view=False)
            if not zoomed:
                root.geometry(f"{root.winfo_width()}x{win_h}")
            self.build(force_h=win_h)
            self._mask_img = None
            self._size = (cv.winfo_width(), cv.winfo_height())
            root.after(150, lambda: setattr(self, "animating", False))
        self._animate(self.ADV_ANIM_MS, step, done)

    def fit_window(self, first=False):
        """حجم النافذة حسب شاشة الشخص: قد المحتوى، وما بيطلع برّا الشاشة."""
        root = self.root
        try:
            if not first and root.state() == "zoomed":
                return
        except Exception:
            pass
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w = min(px(CONTENT_W), int(sw * 0.96))
        h = min(px(self.content_height()), int(sh * 0.88))
        if first:
            x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 2 - px(20))
            root.geometry(f"{w}x{h}+{x}+{y}")
        else:
            root.geometry(f"{w}x{h}")

    def _wheel(self, e):
        try:
            if self.L and px(self.content_height()) > self.cv.winfo_height():
                self.cv.yview_scroll(int(-e.delta / 120) if e.delta else 0, "units")
        except Exception:
            pass

    # ---------- إعادة التشغيل للتحديثات (بيكفي ينحط ملف restart.request جنب البرنامج)
    def restart(self):
        try:
            hidden = self.root.state() == "withdrawn"
        except Exception:
            hidden = False
        try:
            self.meter.close()
        except Exception:
            pass
        self.tray.stop()
        release_single_instance()
        import subprocess
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        exe = pyw if os.path.exists(pyw) else sys.executable
        args = [exe, os.path.abspath(__file__), "--restarted"] + (["--minimized"] if hidden else [])
        try:
            subprocess.Popen(args, cwd=APP_DIR)
        except Exception:
            pass
        self.root.destroy()
        os._exit(0)

    # ---------- عناصر
    # ---------- تحديد النص بالماوس ونسخه
    # ما منستعمل تحديد Tk الجاهز، لأنه على ويندوز بيقسم النص العربي وهو محدّد فبيقلب ترتيبه.
    # بدلها: منحط خلفية زرقا ورا النص كامل، وبتقدر تسحب على كذا نص مع بعض.
    def _setup_selection(self):
        cv = self.cv
        self._sel = []                  # النصوص المحددة
        self._sel_press = None
        cv.tag_bind("sel", "<Enter>", lambda e: cv.config(cursor="xterm"))
        cv.tag_bind("sel", "<Leave>", lambda e: cv.config(cursor=""))
        cv.bind("<ButtonPress-1>", self._sel_down, add="+")
        cv.bind("<B1-Motion>", self._sel_move, add="+")
        cv.bind("<Button-3>", self._sel_menu, add="+")
        self.root.bind("<Control-c>", lambda e: self._sel_copy())
        self.root.bind("<Control-C>", lambda e: self._sel_copy())

    def _current(self):
        it = self.cv.find_withtag("current")
        return (it[0], self.cv.gettags(it[0])) if it else (None, ())

    def _sel_down(self, e):
        it, tags = self._current()
        if "btn" in tags:
            return
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        self._sel_press = (x, y)
        self._sel_set([it] if it and "sel" in tags else [])

    def _sel_move(self, e):
        if not self._sel_press:
            return
        cv = self.cv
        x0, y0 = self._sel_press
        x1, y1 = cv.canvasx(e.x), cv.canvasy(e.y)
        if abs(x1 - x0) < 3 and abs(y1 - y0) < 3:
            return
        hits = [it for it in cv.find_overlapping(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
                if "sel" in cv.gettags(it) and cv.itemcget(it, "text").strip()]
        self._sel_set(hits)

    def _sel_set(self, items):
        cv = self.cv
        if list(items) == [i for i, _ in self._sel]:
            return
        for _, rect in self._sel:
            cv.delete(rect)
        self._sel = []
        hl = mix(A_BLUE, A_BG, 0.45)
        for it in items:
            bb = cv.bbox(it)
            if not bb:
                continue
            rect = cv.create_rectangle(bb[0] - px(3), bb[1], bb[2] + px(3), bb[3], fill=hl, outline="",
                                       tags=("selrect",))
            cv.tag_lower(rect, it)
            cv.tag_raise(rect, "bg")
            cv.tag_raise(it, rect)
            self._sel.append((it, rect))

    def _sel_ids(self):
        return {i for i, _ in getattr(self, "_sel", [])}

    def _sel_text(self):
        cv = self.cv
        rows = []
        for it, _ in self._sel:
            bb = cv.bbox(it)
            txt = cv.itemcget(it, "text")
            for ch in "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u206f":
                txt = txt.replace(ch, "")
            if bb and txt.strip():
                rows.append(((bb[1] + bb[3]) / 2, bb[0], txt.strip()))
        rows.sort(key=lambda r: (round(r[0] / px(14)), -r[1] if self.rtl else r[1]))
        lines, last = [], None
        for y, x, t in rows:
            key = round(y / px(14))
            if lines and key == last:
                lines[-1] += "   " + t
            else:
                lines.append(t)
            last = key
        return "\n".join(lines)

    def _sel_copy(self):
        txt = self._sel_text()
        if txt:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt)
            self.status.config(text=L_("تم النسخ", "Copied"))

    def _sel_menu(self, e):
        if not self._sel:
            it, tags = self._current()
            if not it or "sel" not in tags:
                return
            self._sel_set([it])
        menu = tk.Menu(self.root, tearoff=0, bg=CARD2, fg=FG, activebackground=GREEN_DIM,
                       activeforeground=FG, font=(FONT, 10))
        menu.add_command(label=L_("نسخ", "Copy") + "    Ctrl+C", command=self._sel_copy)
        menu.tk_popup(e.x_root, e.y_root)

    def set_text(self, key, value, fill=None):
        if key not in getattr(self, "T", {}):
            return
        if self.T[key] in self._sel_ids():
            return                          # النص محدّد: ما منغيّره لحد ما تخلص نسخ
        opts = {"text": ltr_numbers(value)}
        if fill:
            opts["fill"] = fill
        self.cv.itemconfig(self.T[key], **opts)

    def set_mode(self, text_, color):
        c, g = self.cv, self.g
        key = (text_, color)
        if key == self._pill_key:
            return
        self._pill_key = key
        from tkinter import font as tkfont
        tw = tkfont.Font(root=c, font=self.F["btn"]).measure(text_) / UI_SCALE
        x0, x1, cy = self.pill_x, self.pill_x + tw + 46, 46
        if self.pill:
            for it in self.pill:
                c.delete(it)
        if g.ok:
            self.pill = g.draw(c, "c_pill", self.rect_x(x0, x1), self.YY(cy) - px(16), px(x1 - x0), tags=("top",))
            for it in self.pill:
                c.tag_lower(it, self.T["mode"])
        left = self.rect_x(x0, x1)          # النص إنجليزي، فالنقطة دايماً عاليسار
        dx = left + px(18)
        c.coords(self.pill_dot, dx - px(4), self.YY(cy) - px(4), dx + px(4), self.YY(cy) + px(4))
        c.tag_raise(self.pill_dot)
        c.itemconfig(self.pill_dot, fill=color)
        c.coords(self.T["mode"], left + px(30), self.YY(cy))
        c.itemconfig(self.T["mode"], anchor="w")
        c.tag_raise(self.T["mode"])
        self.set_text("mode", text_)

    def draw_sum(self, right, left):
        """ملخص الشهر: كل قطعة لحالها (عنوان، كيلوواط، تكلفة) فما بيتلخبط ترتيبها."""
        key = (tuple(right), tuple(left), LANG)
        if key == self._sum_key or not hasattr(self, "sum_geo"):
            return
        self._sum_key = key
        from tkinter import font as tkfont
        cv = self.cv
        cv.delete("sumrun")
        x0, x1, cy = self.sum_geo
        gap = 12

        def run(pieces, start):
            x = start
            for t, f, col in pieces:
                self.dtext(x, cy, t, "e", f, col, tags=("sumrun", "low"))
                x -= tkfont.Font(root=cv, font=self.F[f]).measure(t) / UI_SCALE + gap
            return x
        run(right, x1)
        if left:
            total = sum(tkfont.Font(root=cv, font=self.F[f]).measure(t) / UI_SCALE + gap for t, f, _ in left) - gap
            run(left, x0 + total)

    def draw_chips(self, apps):
        """البرامج: الاسم كامل بخط صغير، والواط جنبه بلون أهدى، وبيناتهم خط رفيع."""
        key = (tuple((n, round(w, 1)) for n, w in apps), LANG)
        if key == self._chips_key:
            return
        self._chips_key = key
        cv, F = self.cv, self.F
        cv.delete("chip")
        from tkinter import font as tkfont
        fn, fw = tkfont.Font(root=cv, font=F["cap"]), tkfont.Font(root=cv, font=F["foot"])
        right, left, cy = self.apps_area
        x = right
        first = True
        for name, w in apps:
            watts = f"{w:.1f} " + L_("واط", "W")
            nw, ww = fn.measure(name) / UI_SCALE, fw.measure(watts) / UI_SCALE
            need = nw + 8 + ww + (0 if first else 29)
            if x - need < left:
                break
            if not first:
                cv.create_line(self.X(x - 14), self.YY(cy - 9), self.X(x - 14), self.YY(cy + 9), fill=A_SEP,
                               tags=("chip", "adv"))
                x -= 29
            self.dtext(x, cy, name, "e", "cap", A_LABEL, tags=("chip", "adv"))
            self.dtext(x - nw - 8, cy, watts, "e", "foot", A_SECOND, tags=("chip", "adv"))
            x -= nw + 8 + ww
            first = False
        if first:
            self.dtext(right, cy, "—", "e", "foot", A_TERT, tags=("chip", "adv"))

    def set_bar(self, frac, color_key):
        bx0, bx1, by = self.lim_geo
        fw = max(8.0, (bx1 - bx0) * frac)
        key = (round(fw, 1), color_key)
        if key == self.lim_fill_key or not self.g.ok:
            return
        self.lim_fill_key = key
        for it in self.lim_fill:
            self.cv.delete(it)
        self.lim_fill = self.g.draw(self.cv, "c_" + color_key, self.rect_x(bx1 - fw, bx1), self.YY(by), px(fw),
                                    tags=("adv",))

    def pick_hours(self, x):
        menu = tk.Menu(self.root, tearoff=0, bg=CARD2, fg=FG, activebackground=GREEN_DIM,
                       activeforeground=FG, font=(FONT, 10))
        for i in range(1, 25):
            menu.add_command(label=L_((f"{i} ساعات" if 3 <= i <= 10 else f"{i} ساعة"), f"{i} h"),
                             command=lambda v=i: self.set_proj_hours(v))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def set_proj_hours(self, h, save=True):
        """كم ساعة كهربا باليوم (مولد 6 أو 8 ساعات...) بتنحسب فيها التوقعات."""
        h = max(1, min(24, int(h)))
        self.proj_hours = h
        hrs = L_(f"{h} ساعات" if 3 <= h <= 10 else (f"{h} ساعة" if h != 2 else "ساعتان"), f"{h} h")
        self.set_text("proj_title", L_("بالاستهلاك الحالي — لو بقي الجهاز يعمل على مدار الساعة",
                                       "At the current rate — if the PC runs around the clock") if h == 24
                      else L_(f"بالاستهلاك الحالي — لو توفّرت الكهرباء {hrs} باليوم",
                              f"At the current rate — with {h} hours of power a day"))
        custom = h not in (24, 8, 6)
        for hours, b, label in getattr(self, "seg", []):
            on = hours == h or (hours == 0 and custom)
            b.set_kind("seg_on" if on else "seg")
            if hours == 0:
                b.set_text(L_(f"{h} س", f"{h} h") if custom else label)
        self.set_text("pc_day", L_(f"في اليوم ({hrs})", f"Per day ({h} h)"))
        self.set_text("pc_week", L_(f"في الأسبوع (7 × {h} س)", f"Per week (7 × {h} h)"))
        self.set_text("pc_month", L_(f"في الشهر (30 × {h} س)", f"Per month (30 × {h} h)"))
        if save:
            self._save_cfg(projection_hours=h)
            self.refresh()

    def current_limit(self):
        lims = sorted(self.cfg.get("monthly_alerts", [100]) or [100])
        return lims[-1]

    def set_limit(self, v):
        self._save_cfg(monthly_alerts=[int(v)])
        self.refresh()

    def pick_limit(self):
        menu = tk.Menu(self.root, tearoff=0, bg=CARD2, fg=FG, activebackground=GREEN_DIM,
                       activeforeground=FG, font=(FONT, 10))
        for v in list(range(50, 501, 50)) + [600, 700, 800, 1000]:
            menu.add_command(label=f"{v} {SYM}", command=lambda vv=v: self.set_limit(vv))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _save_cfg(self, **changes):
        self.cfg.update(changes)
        try:
            disk = load_json(CONFIG_PATH, {})
            disk.update(changes)
            save_json(CONFIG_PATH, disk)
        except Exception:
            pass

    # ---------- أحداث
    def poll_queue(self):
        while not self.queue.empty():
            cmd = self.queue.get()
            if cmd == "show":
                self.show()
            elif cmd == "apps":
                self.show()
                AppsWindow(self)
            elif cmd == "stats":
                self.show()
                StatsWindow(self)
            elif cmd == "pdf":
                self.show()
                PdfDialog(self)
            elif cmd == "reports":
                open_folder(reports_dir(self.cfg))
            elif cmd == "settings":
                self.show()
                SettingsDialog(self)
            elif cmd == "quit":
                self.quit()
                return
            elif isinstance(cmd, tuple) and cmd[0] == "msg":
                self.status.config(text=cmd[1])
            elif isinstance(cmd, tuple) and cmd[0] == "notify":
                self.notify(cmd[1], cmd[2])
        if os.path.exists(SHOW_FLAG):
            try:
                os.remove(SHOW_FLAG)
            except OSError:
                pass
            self.show()
        if os.path.exists(RESTART_FLAG):          # تحديث جديد: بيطفي وبيشغّل النسخة الجديدة
            try:
                os.remove(RESTART_FLAG)
            except OSError:
                pass
            self.restart()
            return
        self.root.after(250, self.poll_queue)

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide(self):
        if self.tray.ok:
            self.root.withdraw()
            if not self.hidden_note_shown:
                self.hidden_note_shown = True
                self.tray.notify(L_("PowerMeter يعمل في الخلفية", "PowerMeter is running in the background"),
                                 L_("يستمر البرنامج في الحساب. افتحه من الأيقونة بجانب الساعة، وللإغلاق: انقر بالزر الأيمن ثم «خروج»",
                                    "It keeps measuring. Open it from the icon next to the clock; to quit: right-click > Exit"))
        else:
            self.root.iconify()

    def quit(self):
        self.meter.close()
        self.tray.stop()
        self.root.destroy()

    def reset(self):
        if messagebox.askyesno(L_("إعادة ضبط العدّاد", "Reset counter"),
                               L_("هل تريد تصفير عدّاد «منذ أول تشغيل»؟\nستُحفظ الأرقام الحالية في الإحصائيات.",
                                  "Reset the «Since first run» counter?\nThe current numbers will be kept in Statistics."),
                               parent=self.root):
            self.meter.reset_session()
            self.refresh()

    def toggle_auto(self, value):
        if not set_autostart(value):
            self.auto_toggle.set(autostart_enabled())
            messagebox.showwarning(L_("تشغيل تلقائي", "Autostart"),
                                   L_("تعذّر تعديل التشغيل التلقائي.", "Could not change autostart."), parent=self.root)

    def _bg(self, fn, done):
        def run():
            ok = fn()
            self.queue.put(("msg", done[0] if ok else done[1]))
        threading.Thread(target=run, daemon=True).start()

    def toggle_efficiency(self):
        self.eff_on = not self.eff_on
        on = self.eff_on
        self._bg(lambda: self.saver.set_efficiency(on),
                 (L_("تم تفعيل وضع توفير الطاقة", "Power saver is on") if on else L_("تمت العودة إلى الوضع العادي", "Back to normal"),
                  L_("تعذّر تغيير وضع الطاقة على هذا الجهاز", "Could not change the power mode")))

    def toggle_dim(self):
        self.dimmed = not self.dimmed
        level = self.cfg.get("saver_brightness", 40) if self.dimmed else None
        self._bg(lambda: self.saver.set_brightness(level),
                 (L_("تم تخفيف الإضاءة", "Screen dimmed") if self.dimmed else L_("تمت استعادة الإضاءة", "Brightness restored"),
                  L_("تعذّر تغيير الإضاءة (بعض الشاشات لا تسمح بذلك)", "Could not change brightness on this screen")))

    def check_daily_reports(self):
        """أي يوم خلص وما إله تقرير لسا (حتى لو الجهاز كان طافي) بينعمله تقرير PDF لحاله."""
        if self.reporting or not self.cfg.get("daily_reports", True):
            return
        m = self.meter
        today = date.today().isoformat()
        with m.lock:
            done = set(m.data.setdefault("reports_done", []))
            pending = sorted(k for k, d in m.data["days"].items()
                             if k < today and k not in done and d.get("wh", 0) > 0.5)
        if not pending:
            return
        self.reporting = True

        def work():
            made = []
            for k in pending[-31:]:
                try:
                    folder = os.path.join(reports_dir(self.cfg), k[:7])
                    os.makedirs(folder, exist_ok=True)
                    export_pdf(m, os.path.join(folder, f"تقرير {k}.pdf"), "today", day=k)
                    made.append(k)
                except Exception:
                    pass
            with m.lock:
                lst = m.data.setdefault("reports_done", [])
                lst.extend(k for k in pending if k not in lst)   # ما منرجع نحاول بالأيام القديمة
                m.data["reports_done"] = lst[-400:]
                m.save()
            if made:
                k = made[-1]
                d = m.data["days"].get(k, {})
                kwh = d.get('wh', 0) / 1000
                cost = kwh * self.cfg['price_per_kwh']
                self.queue.put(("notify", L_("تم حفظ تقرير يوم ", "Daily report saved: ") + k,
                                L_(f"استهلكت {kwh:.3f} كيلوواط ساعة بتكلفة {cost:.2f} {SYM}. التقرير في مجلد «التقارير اليومية».",
                                   f"{kwh:.3f} kWh, costing {cost:.2f} {SYM}. Saved in the daily reports folder.")))
            self.reporting = False

        threading.Thread(target=work, daemon=True).start()

    def notify(self, title, msg):
        if not self.tray.notify(title, msg):
            self.status.config(text=f"{title}: {msg}")

    # ---------- التحديث
    def anim_tick(self):
        m = self.meter
        if not self.animating:          # وقت الأنيميشن منخلّي الرسم كله للحركة
            self.gauge.update(m.wall if m.ac else 0.0)
        self.root.after(40, self.anim_tick)

    def slow_tick(self):
        try:
            if not self.animating:
                self.refresh()
        except Exception:
            if not getattr(self, "_logged", False):
                self._logged = True
                log_error()
        self.root.after(1000, self.slow_tick)

    def refresh(self):
        m, cfg = self.meter, self.cfg
        price = cfg["price_per_kwh"]
        W_ = L_("واط", "W")
        with m.lock:
            ac, pct = m.ac, m.percent
            disp = m.wall if ac else 0.0
            cost_w = m.cost_watts()
            cpu, charge, device = m.cpu, m.charge, m.device
            today = dict(m.day())
            mk = m.month_kwh()
            msec = m.month_seconds()
            fore = m.month_forecast_wh() / 1000.0
            s = dict(m.session)
            source, lhm_ok, kind = m.source, m.lhm_ok, m.source_kind
            month = date.today().strftime("%Y-%m")
            alerts = m.data.setdefault("alerts", {}).setdefault(month, [])
            typical = m.typical_watts()
            yd = m.data["days"].get((date.today() - timedelta(days=1)).isoformat())
        st = self.set_text
        td = date.today()
        st("date", f"{td.day:02d} / {td.month:02d} / {td.year}")
        pct_t = "" if pct == 255 else f"  •  {pct}%"
        if ac:
            self.set_mode("On charger" + pct_t, A_GREEN)
            st("cur_val", f"{disp:.1f} {W_}", watt_color(disp))
            # على الشاحن ما في حساس بالبريز: الرقم تقدير (الجهاز + شحن البطارية + فاقد الشاحن)
            st("cur_1", L_("من الشبكة • تقدير", "From the wall • estimated"), A_SECOND)
            st("cur_2", L_(f"الجهاز {device:.1f} واط  •  المعالج {cpu:.1f}", f"Laptop {device:.1f} W  •  CPU {cpu:.1f}"))
            st("cur_3", L_(f"شحن البطارية {charge:.1f} واط", f"Charging battery {charge:.1f} W") if charge > 0.5
               else L_("البطارية ممتلئة", "Battery full"))
        else:
            self.set_mode("Power cut  •  On battery" + pct_t, A_YELLOW)
            st("cur_val", f"0.0 {W_}", A_TERT)
            st("cur_1", L_("الحساب متوقف حتى عودة الكهرباء", "Paused until power is back"), A_YELLOW)
            st("cur_2", L_(f"يستهلك الحاسوب {device:.1f} واط من البطارية", f"Laptop uses {device:.1f} W from battery"))
            st("cur_3", L_("لا يُحتسب عليك شيء الآن", "Nothing is billed right now"))
        if LANG == "en":
            src = {"lhm": "Sensor reading", "em": "Windows energy meter", "est": "Estimate"}.get(kind, "")
            st("cur_4", ("On battery • measured" if not ac else f"On charger • {src}"))
        else:
            st("cur_4", source)

        if self.last_ac is None:
            self.last_ac = ac
        elif ac != self.last_ac:
            self.last_ac = ac
            if ac:
                self.notify(L_("عادت الكهرباء", "Power is back"),
                            L_("استأنف البرنامج حساب الاستهلاك.", "PowerMeter is measuring again."))
            else:
                self.notify(L_("انقطعت الكهرباء", "Power cut"),
                            L_("الحاسوب يعمل على البطارية، والحساب متوقف حتى عودة الكهرباء.",
                               "Running on battery; measuring is paused until power is back."))

        per_hour = cost_w / 1000 * price
        st("t_rate_val", f"{per_hour:.2f} {SYM}")
        st("t_rate_s1", L_("بالساعة", "per hour"))
        st("t_rate_s2", L_(f"{price:g} {SYM} للكيلو", f"{price:g} {SYM} / kWh"))
        st("t_today_val", money(today["wh"] / 1000 * price))
        st("t_today_s1", f"{today['wh'] / 1000:.3f} kWh")
        st("t_today_s2", L_(f"التشغيل {fmt_hours(today['seconds'])}", f"On {fmt_hours(today['seconds'])}"))
        st("t_month_val", money(mk * price))
        st("t_month_s1", f"{mk:.3f} kWh")
        st("t_month_s2", L_(f"التشغيل {fmt_hours(msec)}", f"On {fmt_hours(msec)}"))
        st("t_fore_val", money(fore * price))
        st("t_fore_s1", f"{fore:.2f} kWh")
        st("t_fore_s2", L_("حسب استهلاكك", "at your usage"))

        hpd = self.proj_hours
        for kind_, mult in (("hour", 1), ("day", hpd), ("week", 7 * hpd), ("month", 30 * hpd)):
            amount = per_hour * mult
            st(f"pv_{kind_}", f"{amount:.4f} {SYM}" if mult == 1 else money(amount))

        top_apps = [a for a in self.tracker.now if a[1] >= 0.05][:8]
        if self.apps_area:
            self.draw_chips(top_apps)

        st("ses_val", money(s["wh"] / 1000 * price))
        st("ses_s1", f"{s['wh'] / 1000:.3f} kWh")
        st("ses_s2", L_(f"التشغيل {fmt_hours(s['seconds'])} ساعة • منذ {s['start'][:10]}",
                        f"On {fmt_hours(s['seconds'])} h • since {s['start'][:10]}"))

        month_cost = mk * price
        target = self.current_limit()
        st("lim_cap", L_("الحد الشهري  •  تنبيه صوتي عند بلوغه", "Monthly limit  •  sound alert"))
        st("lim_val", L_(f"{money(month_cost)}  من  {target:g} {SYM}", f"{money(month_cost)}  of  {target:g} {SYM}"))
        frac = min(month_cost / target, 1.0) if target else 0
        if self.advanced:
            self.set_bar(frac, "bar_g" if frac < 0.8 else ("bar_y" if frac < 1 else "bar_r"))
        for v, b in self.lim_btns:
            on = v == target or (v == 0 and target not in (100, 200, 300))
            b.set_kind("seg_on" if on else "seg")
            if v == 0:
                b.set_text(f"{target:g} {SYM}" if target not in (100, 200, 300) else L_("أخرى…", "Other…"))
        if month_cost >= target and target not in alerts:
            with m.lock:
                alerts.append(target)
                m.save()
            if cfg.get("alert_sound", True):
                play_chime()
            self.notify(L_(f"بلغت {target:g} {SYM} هذا الشهر", f"You reached {target:g} {SYM} this month"),
                        L_(f"استهلكت {mk:.2f} كيلوواط ساعة هذا الشهر بتكلفة {money(month_cost)}. "
                           f"التوقّع لنهاية الشهر: {money(fore * price)}",
                           f"{mk:.2f} kWh this month, costing {money(month_cost)}. "
                           f"Month-end forecast: {money(fore * price)}"))

        limit_w = cfg.get("high_watts") or max(30.0, typical * 1.5)
        now = time.time()
        if disp > limit_w:
            self.high_since = self.high_since or now
        else:
            self.high_since = None
        self.high = bool(self.high_since and now - self.high_since > 60)
        if self.high:
            worst = top_apps[0][0] if top_apps else ""
            st("sav_title", L_(f"استهلاكك مرتفع ({disp:.0f} واط)", f"High usage ({disp:.0f} W)"), A_YELLOW)
            st("sav_sub", (L_(f"أكثر برنامج: {worst}", f"Top app: {worst}") if worst
                           else L_("جرّب تخفيف الإضاءة أو تفعيل التوفير", "Try dimming or the power saver")))
            if now - self.last_high_note > 1800 and cfg.get("high_notify", True):
                self.last_high_note = now
                self.notify(L_("استهلاك الكهرباء مرتفع", "High power usage"),
                            L_(f"يستهلك الحاسوب {disp:.0f} واط ({per_hour:.2f} {SYM} بالساعة).",
                               f"The laptop draws {disp:.0f} W ({per_hour:.2f} {SYM} per hour)."))
        else:
            st("sav_title", L_("استهلاكك طبيعي", "Normal usage"), A_GREEN)
            st("sav_sub", L_(f"التنبيه عند تجاوز {limit_w:.0f} واط", f"Alert above {limit_w:.0f} W"))
        if self.b_eff:
            self.b_eff.set_text(L_("الوضع العادي", "Normal mode") if self.eff_on else L_("تفعيل التوفير", "Turn on saver"))
            self.b_dim.set_text(L_("استعادة الإضاءة", "Restore") if self.dimmed else L_("تخفيف الإضاءة", "Dim screen"))

        right = [(L_("مجموع الشهر", "This month"), "cap", A_SECOND),
                 (f"{td.month:02d} / {td.year}", "cap", A_TERT),
                 ("|", "cap", A_SEP),
                 (f"{mk:.3f} kWh", "head", A_LABEL),
                 ("•", "foot", A_TERT),
                 (money(mk * price), "head", A_GREEN)]
        left = ([(L_("أمس", "Yesterday"), "foot", A_TERT),
                 (f"{yd['wh'] / 1000:.3f} kWh", "foot", A_SECOND),
                 ("•", "foot", A_TERT),
                 (money(yd['wh'] / 1000 * price), "foot", A_SECOND)] if yd else [])
        self.draw_sum(right, left)
        ram, cpu_pct = process_usage() if now - getattr(self, "_usage_t", 0) >= 2 else (0, 0)
        if now - getattr(self, "_usage_t", 0) >= 2:
            self._usage_t = now
            st("usage", f"RAM {ram:.0f} MB  •  CPU {cpu_pct:.1f}%")
        if now - self.last_report_check > 60:
            self.last_report_check = now
            self.check_daily_reports()

        self.tray.tooltip(f"PowerMeter • {disp:.0f} W • {money(today['wh'] / 1000 * price)}" if ac
                          else f"PowerMeter • Power cut • {money(today['wh'] / 1000 * price)}")


# ---------------------------------------------------------------- نسخة وحدة بس
SHOW_FLAG = os.path.join(APP_DIR, "show.request")


_MUTEX = None


def release_single_instance():
    """منفلت القفل قبل ما نشغّل النسخة الجديدة (إعادة التشغيل)."""
    global _MUTEX
    if IS_WIN and _MUTEX:
        try:
            ctypes.windll.kernel32.CloseHandle(_MUTEX)
        except Exception:
            pass
    _MUTEX = None


def already_running():
    """إذا البرنامج شغّال، منطلب منه يبيّن النافذة ومنطلع (عشان ما ينحسب الاستهلاك مرتين)."""
    global _MUTEX
    if not IS_WIN:
        return False
    try:
        k = ctypes.windll.kernel32
        k.CreateMutexW.restype = wintypes.HANDLE
        for attempt in range(20):            # وقت إعادة التشغيل النسخة القديمة لسا بتسكّر
            _MUTEX = k.CreateMutexW(None, False, "Local\\PowerMeterSingleInstance")
            if k.GetLastError() != 183:
                return False
            k.CloseHandle(_MUTEX)
            _MUTEX = None
            if "--restarted" not in sys.argv:
                break
            time.sleep(0.25)
        if True:   # ERROR_ALREADY_EXISTS
            open(SHOW_FLAG, "w").close()
            return True
    except Exception:
        pass
    return False


def main():
    if already_running():
        return
    cfg = load_config()
    meter = Meter(cfg)
    threading.Thread(target=meter.run_forever, daemon=True).start()
    if "--console" in sys.argv:
        try:
            while True:
                time.sleep(5)
                print(f"{datetime.now():%H:%M:%S}  wall {meter.wall:5.1f} W  device {meter.device:5.1f} W  "
                      f"today {meter.day()['wh'] / 1000:.3f} kWh  [{meter.source}]")
        except KeyboardInterrupt:
            meter.close()
        return
    install_arabic_fix(cfg.get("arabic_fix", "auto"), cfg.get("latin_digits", True))
    enable_sharp_display()
    load_fonts()
    if IS_WIN:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PowerMeter.App")
        except Exception:
            pass
    if not cfg.get("autostart_set"):
        set_autostart(True)
        cfg["autostart_set"] = True
        save_json(CONFIG_PATH, cfg)
    elif autostart_enabled() and autostart_value() != startup_command():
        set_autostart(True)          # إذا انتقل البرنامج أو تغيّر بايثون، منحدّث المسار
    minimized = "--minimized" in sys.argv
    try:
        app = App(meter, minimized=minimized)
    except Exception:
        log_error()                # ما منخلّي نافذة بيضا معلّقة: منسكّر كل إشي
        try:
            meter.close()
        except Exception:
            pass
        os._exit(1)
    try:
        save_json(os.path.join(APP_DIR, "status.json"), {
            "started": datetime.now().isoformat(timespec="seconds"),
            "started_hidden": minimized,
            "tray_ok": app.tray.ok,
            "autostart": autostart_value(),
            "expected": startup_command(),
            "python": sys.executable,
        })
    except Exception:
        pass
    app.root.mainloop()


if __name__ == "__main__":
    main()
