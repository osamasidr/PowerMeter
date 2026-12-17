# -*- coding: utf-8 -*-
"""فحص الجهاز قبل تشغيل PowerMeter: بيبيّن شو جاهز وشو ناقص، وكيف ينحل.
--continue : بيظهر زر «إنشاء الاختصارات وتشغيل البرنامج» (للتثبيت بخطوة واحدة)."""
import ctypes
import os
import platform
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
IS_WIN = sys.platform.startswith("win")
OK, WARN, BAD = "ok", "warn", "bad"
results = []          # (الحالة، العنوان، التفاصيل)


def add(state, title, detail=""):
    results.append((state, title, detail))


def check_windows():
    if not IS_WIN:
        add(BAD, "نظام التشغيل", "البرنامج مصمَّم لويندوز 10 و11 فقط.")
        return
    try:
        build = sys.getwindowsversion().build
    except Exception:
        build = 0
    name = "ويندوز 11" if build >= 22000 else "ويندوز 10"
    if build >= 17763:
        add(OK, "نظام التشغيل", f"{name} (الإصدار {build}).")
    elif build >= 10240:
        add(WARN, "نظام التشغيل", f"{name} قديم (الإصدار {build}). يُفضَّل تحديث ويندوز، فبعض الميزات قد لا تعمل.")
    else:
        add(BAD, "نظام التشغيل", "يتطلب البرنامج ويندوز 10 أو أحدث.")
    if platform.machine().endswith("64"):
        add(OK, "معمارية الجهاز", "64-bit.")
    else:
        add(WARN, "معمارية الجهاز", f"{platform.machine()} — البرنامج مُختبَر على أجهزة 64-bit.")


def check_python():
    v = sys.version_info
    if v >= (3, 10):
        add(OK, "بايثون", f"الإصدار {v.major}.{v.minor}.{v.micro}.")
    else:
        add(BAD, "بايثون", f"الإصدار {v.major}.{v.minor} قديم. ثبّت 3.10 أو أحدث (الخطوة 1).")
    try:
        import tkinter
        r = tkinter.Tk()
        r.withdraw()
        r.destroy()
        add(OK, "واجهة tkinter", f"تعمل (Tk {tkinter.TkVersion}).")
    except Exception as e:
        add(BAD, "واجهة tkinter", f"غير متوفرة: {e}. أعد تثبيت بايثون مع خيار tcl/tk.")


def check_files():
    need = ["PowerMeter.pyw", "icon.ico", "icon.png", os.path.join("assets", "atlas.json"),
            os.path.join("assets", "chime.wav"), os.path.join("fonts", "IBMPlexSansArabic-Regular.ttf"),
            os.path.join("fonts", "pdf", "IBMPlexSansArabic-SemiBold.ttf")]
    missing = [n for n in need if not os.path.exists(os.path.join(HERE, n))]
    if missing:
        add(BAD, "ملفات البرنامج", "ناقص: " + "، ".join(missing) + ". فكّ ضغط الملف كاملاً من جديد.")
    else:
        add(OK, "ملفات البرنامج", "كل الملفات موجودة.")
    vendor = os.path.join(HERE, "vendor")
    sys.path.insert(0, vendor)
    bad = []
    for mod in ("openpyxl", "reportlab", "pystray", "bidi", "arabic_reshaper"):
        try:
            if mod == "reportlab":
                try:
                    import PIL  # noqa: F401
                except ImportError:
                    sys.path.append(os.path.join(vendor, "_pilstub"))
            __import__(mod)
        except Exception:
            bad.append(mod)
    if bad:
        add(BAD, "المكتبات المرفقة", "لا تعمل: " + "، ".join(bad) + ". فكّ ضغط الملف كاملاً من جديد.")
    else:
        add(OK, "المكتبات المرفقة", "تقارير PDF والأيقونة بجانب الساعة جاهزة.")


def check_location():
    low = HERE.lower()
    if any(p in low for p in ("\\temp\\", "\\appdata\\local\\temp", ".zip", ".rar")):
        add(BAD, "مكان البرنامج", "البرنامج يعمل من داخل ملف مضغوط أو مجلد مؤقت. فكّ الضغط أولاً وضع المجلد في مكان دائم.")
    elif "\\downloads\\" in low:
        add(WARN, "مكان البرنامج", "المجلد داخل «التنزيلات». يُفضَّل نقله إلى «المستندات» قبل إنشاء الاختصارات.")
    elif "onedrive" in low:
        add(WARN, "مكان البرنامج", "المجلد داخل OneDrive. يعمل، لكن المزامنة المستمرة قد تؤخر الحفظ أحياناً.")
    else:
        add(OK, "مكان البرنامج", HERE)
    try:
        test = os.path.join(HERE, ".write_test")
        with open(test, "w") as f:
            f.write("ok")
        os.remove(test)
        add(OK, "صلاحية الكتابة", "يمكن للبرنامج حفظ بياناته وتقاريره.")
    except Exception:
        add(BAD, "صلاحية الكتابة", "لا يمكن الحفظ في هذا المجلد (مثل Program Files). انقله إلى «المستندات».")
    try:
        free = shutil.disk_usage(HERE).free / 1e6
        add(OK if free > 200 else WARN, "المساحة الفارغة", f"{free:,.0f} ميغابايت.")
    except Exception:
        pass


def check_power():
    if not IS_WIN:
        return

    class SPS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
    s = SPS()
    try:
        ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))
        if s.BatteryFlag == 128 or s.BatteryFlag == 255:
            add(WARN, "البطارية", "لا توجد بطارية (حاسوب مكتبي). سيعمل البرنامج بالتقدير، ولن يكتشف انقطاع الكهرباء.")
        else:
            add(OK, "البطارية", f"موجودة ({s.BatteryLifePercent}%). القياس على البطارية دقيق.")
    except Exception:
        add(WARN, "البطارية", "تعذّر قراءة حالة البطارية.")
    # عدّاد الطاقة المدمج بويندوز (Energy Meter)
    try:
        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.restype = pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32
        q, h = ctypes.c_void_p(), ctypes.c_void_p()
        ok = pdh.PdhOpenQueryW(None, None, ctypes.byref(q)) == 0 and \
            pdh.PdhAddEnglishCounterW(q, ctypes.c_wchar_p(r"\Energy Meter(*)\Power"), None, ctypes.byref(h)) == 0
        if ok:
            add(OK, "قياس المعالج", "عدّاد الطاقة في ويندوز متوفر: قراءة المعالج دقيقة.")
        else:
            add(WARN, "قياس المعالج", "جهازك لا يوفّر عدّاد الطاقة، فسيقدّر البرنامج استهلاك المعالج تقديراً.")
    except Exception:
        add(WARN, "قياس المعالج", "تعذّر الوصول إلى عدّادات الأداء؛ سيُستخدم التقدير.")


def check_sac():
    if not IS_WIN:
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
            state = winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0]
        names = {0: "متوقف", 1: "مفعّل", 2: "قيد التقييم"}
        add(OK, "Smart App Control", f"{names.get(state, state)} — البرنامج لا يحتوي على exe أو dll، فلن يمنعه.")
    except Exception:
        add(OK, "Smart App Control", "غير مفعّل أو غير موجود.")


def check_running():
    if not IS_WIN:
        return
    try:
        h = ctypes.windll.kernel32.OpenMutexW(0x00100000, False, "Local\\PowerMeterSingleInstance")
        if h:
            ctypes.windll.kernel32.CloseHandle(h)
            add(WARN, "نسخة تعمل حالياً", "البرنامج يعمل الآن. لتطبيق أي تحديث: الأيقونة بجانب الساعة > الزر الأيمن > خروج، ثم شغّله من جديد.")
    except Exception:
        pass


def run_all():
    for fn in (check_windows, check_python, check_files, check_location, check_power, check_sac, check_running):
        try:
            fn()
        except Exception as e:
            add(WARN, fn.__name__, str(e))


def save_log():
    try:
        with open(os.path.join(HERE, "فحص الجهاز.txt"), "w", encoding="utf-8") as f:
            sym = {OK: "[OK]  ", WARN: "[!]   ", BAD: "[X]   "}
            for st, t, d in results:
                f.write(f"{sym[st]}{t}: {d}\n")
    except Exception:
        pass


def show(with_continue):
    import tkinter as tk
    BG, CARD, FG, DIM = "#0d1513", "#18211e", "#F5F7F6", "#A9B3AF"
    COL = {OK: "#30D158", WARN: "#FFD60A", BAD: "#FF453A"}
    SYM = {OK: "✓", WARN: "!", BAD: "✕"}
    root = tk.Tk()
    root.title("PowerMeter — فحص الجهاز")
    root.configure(bg=BG)
    try:
        root.iconbitmap(default=os.path.join(HERE, "icon.ico"))
    except Exception:
        pass
    if IS_WIN:
        for p in (os.path.join(HERE, "fonts", "IBMPlexSansArabic-Regular.ttf"),
                  os.path.join(HERE, "fonts", "IBMPlexSansArabic-Bold.ttf")):
            try:
                ctypes.windll.gdi32.AddFontResourceExW(p, 0x10, 0)
            except Exception:
                pass
    from tkinter import font as tkfont
    fam = "IBM Plex Sans Arabic" if "IBM Plex Sans Arabic" in tkfont.families(root) else "Segoe UI"
    bad = sum(1 for r in results if r[0] == BAD)
    warn = sum(1 for r in results if r[0] == WARN)
    head = "الجهاز جاهز لتشغيل PowerMeter" if not bad else "يوجد ما يمنع التشغيل — راجع العناصر الحمراء"
    tk.Label(root, text=head, bg=BG, fg=COL[BAD] if bad else COL[OK], font=(fam, 15, "bold")).pack(anchor="e", padx=24, pady=(20, 2))
    tk.Label(root, text=f"{len(results)} فحصاً  •  {warn} تنبيه  •  {bad} مشكلة", bg=BG, fg=DIM,
             font=(fam, 10)).pack(anchor="e", padx=24, pady=(0, 12))
    box = tk.Frame(root, bg=BG)
    box.pack(fill="both", expand=True, padx=20)
    for st, title, detail in results:
        row = tk.Frame(box, bg=CARD, padx=14, pady=8)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=SYM[st], bg=CARD, fg=COL[st], font=(fam, 14, "bold"), width=2).pack(side="right")
        txt = tk.Frame(row, bg=CARD)
        txt.pack(side="right", fill="x", expand=True, padx=(0, 8))
        tk.Label(txt, text=title, bg=CARD, fg=FG, font=(fam, 11, "bold"), anchor="e").pack(anchor="e")
        if detail:
            tk.Label(txt, text=detail, bg=CARD, fg=DIM, font=(fam, 9), anchor="e", justify="right",
                     wraplength=560).pack(anchor="e")
    bar = tk.Frame(root, bg=BG)
    bar.pack(fill="x", padx=24, pady=16)

    def go():
        root.destroy()
        sys.path.insert(0, HERE)
        import importlib.util
        spec = importlib.util.spec_from_file_location("make_shortcuts", os.path.join(HERE, "make_shortcuts.pyw"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.main()

    if with_continue:
        b = tk.Button(bar, text="إنشاء الاختصارات وتشغيل البرنامج", command=go,
                      bg="#30D158" if not bad else "#3a3f3e", fg="#04210d", font=(fam, 11, "bold"),
                      relief="flat", padx=18, pady=6, state="normal" if not bad else "disabled", cursor="hand2")
        b.pack(side="right")
    tk.Button(bar, text="إغلاق", command=root.destroy, bg=CARD, fg=FG, font=(fam, 10), relief="flat",
              padx=16, pady=6, cursor="hand2").pack(side="right", padx=8)
    tk.Label(bar, text="حُفظت النتيجة في «فحص الجهاز.txt»", bg=BG, fg=DIM, font=(fam, 9)).pack(side="left")
    root.update_idletasks()
    w, h = max(root.winfo_reqwidth(), 680), root.winfo_reqheight()
    root.geometry(f"{w}x{h}+{(root.winfo_screenwidth() - w) // 2}+{max(0, (root.winfo_screenheight() - h) // 2 - 30)}")
    root.mainloop()


if __name__ == "__main__":
    run_all()
    save_log()
    show("--continue" in sys.argv)
