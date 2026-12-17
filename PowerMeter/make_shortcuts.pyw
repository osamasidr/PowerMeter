# -*- coding: utf-8 -*-
"""بيعمل اختصار لـ PowerMeter على سطح المكتب وبقائمة ابدأ، وبعدين بيشغّل البرنامج.
بيستعمل IShellLink من ويندوز مباشرة عن طريق ctypes (بدون مكتبات إضافية)."""
import ctypes
import os
import subprocess
import sys
import uuid
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET_SCRIPT = os.path.join(HERE, "PowerMeter.pyw")
ICON = os.path.join(HERE, "icon.ico")
NAME = "PowerMeter - عدّاد الكهرباء.lnk"


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        super().__init__()
        u = uuid.UUID(text)
        self.Data1, self.Data2, self.Data3 = u.fields[0], u.fields[1], u.fields[2]
        for i, b in enumerate(u.bytes[8:]):
            self.Data4[i] = b


CLSID_ShellLink = GUID("00021401-0000-0000-C000-000000000046")
IID_IShellLinkW = GUID("000214F9-0000-0000-C000-000000000046")
IID_IPersistFile = GUID("0000010b-0000-0000-C000-000000000046")
FOLDERID_Desktop = GUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
FOLDERID_Programs = GUID("A77F5D77-2E2B-44C3-A6A2-ABA601054A51")

ole32 = ctypes.OleDLL("ole32")
shell32 = ctypes.OleDLL("shell32")


def method(obj, index, *argtypes):
    """بيجيب دالة رقم index من جدول دوال واجهة COM."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    fn = proto(vtbl[index])
    return lambda *args: fn(obj, *args)


def known_folder(guid):
    p = ctypes.c_wchar_p()
    shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p))
    path = p.value
    ctypes.windll.ole32.CoTaskMemFree(p)
    return path


def make_link(path, target, args, workdir, icon, desc):
    link = ctypes.c_void_p()
    ole32.CoCreateInstance(ctypes.byref(CLSID_ShellLink), None, 1, ctypes.byref(IID_IShellLinkW),
                           ctypes.byref(link))
    try:
        method(link, 20, wintypes.LPCWSTR)(target)                      # SetPath
        method(link, 11, wintypes.LPCWSTR)(args)                        # SetArguments
        method(link, 9, wintypes.LPCWSTR)(workdir)                      # SetWorkingDirectory
        method(link, 7, wintypes.LPCWSTR)(desc)                         # SetDescription
        method(link, 17, wintypes.LPCWSTR, ctypes.c_int)(icon, 0)       # SetIconLocation
        pf = ctypes.c_void_p()
        method(link, 0, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(IID_IPersistFile), ctypes.byref(pf))           # QueryInterface
        try:
            method(pf, 6, wintypes.LPCWSTR, wintypes.BOOL)(path, True)  # Save
        finally:
            method(pf, 2)()                                             # Release
    finally:
        method(link, 2)()                                               # Release


def msg(text, title="PowerMeter", icon=0x40):
    ctypes.windll.user32.MessageBoxW(None, text, title, icon)


def main():
    if not os.path.exists(TARGET_SCRIPT):
        msg("لم يُعثر على PowerMeter.pyw بجانب هذا الملف.\nأبقِ الملفات معاً كما استُخرجت من ملف zip.", icon=0x10)
        return
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    ole32.CoInitialize(None)
    made, failed = [], []
    for fid, where in ((FOLDERID_Desktop, "سطح المكتب"), (FOLDERID_Programs, "قائمة ابدأ")):
        try:
            folder = known_folder(fid)
            make_link(os.path.join(folder, NAME), pyw, f'"{TARGET_SCRIPT}"', HERE, ICON,
                      "عدّاد كهرباء الحاسوب")
            made.append(where)
        except Exception as e:
            failed.append(f"{where}: {e}")
    ctypes.windll.ole32.CoUninitialize()
    try:
        subprocess.Popen([pyw, TARGET_SCRIPT], cwd=HERE)
    except Exception:
        pass
    if failed:
        msg("تم إنشاء اختصار في: " + "، ".join(made or ["لا مكان"]) + "\n\nتعذّر:\n" + "\n".join(failed), icon=0x30)
    else:
        msg("تم بنجاح! أُنشئ اختصار لـ PowerMeter على سطح المكتب وفي قائمة ابدأ،\nوتم تشغيل البرنامج.")


if __name__ == "__main__":
    main()
