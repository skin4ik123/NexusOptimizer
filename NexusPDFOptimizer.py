#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nexus Optimizer 3.x

Ключевые изменения относительно 2.9.x:
- один корневой интерфейс (без рекурсивных mainloop и утечки Tcl-интерпретаторов);
- безопасное сохранение оригиналов: ни один путь кода не удаляет исходник,
  пока не подтверждено, что он сохранён;
- GPU-кодирование видео (Intel QSV / NVENC / AMF / Media Foundation)
  с автоопределением и автоматическим откатом на CPU;
- живой прогресс FFmpeg через -progress pipe:1 (без зависимости от \\r/\\n);
- Скан→PDF: правильный физический размер страницы (A4 / реальный DPI);
- ICC-профили сохраняются, HEIC/HEIF/AVIF поддержаны (pillow-heif);
- рекурсивная обработка папок, выбор папки результата, потоки в UI;
- атомарная запись настроек, лог в %APPDATA%\\NexusOptimizer\\nexus.log,
  глобальный excepthook с окном ошибки;
- отдельная временная папка на каждый запуск (несколько копий не мешают
  друг другу).
"""

from __future__ import annotations

import os
import sys
# Run as a script the module is __main__; the window modules import it by
# name, which must not load and run a second copy of this file.
if __name__ == "__main__":
    sys.modules.setdefault("NexusPDFOptimizer", sys.modules["__main__"])
import io
import json
import time
import re
import atexit
import ctypes
import functools
import socket
import traceback
import threading
import queue
import tempfile
import shutil
import subprocess
import logging
import math
import base64
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import multiprocessing
from typing import List, Tuple, Optional
from datetime import datetime, timedelta
from nexus_support import (AtomicOutput, ProcessingCancelled, paths_alias,
                           allocate_stage, cleanup_stage_journal, copy_atomic,
                           process_alive, available_memory, resource_workers,
                           parse_target_bytes, limited_video_scale, remove_owned_tree, unlink_owned)
import nexus_workers
import nexus_media
import nexus_mrc
from nexus_session import ScanStore
from nexus_labels import LABELS

_PDF_WORKER_MODE = "--nexus-pdf-worker" in sys.argv

APP_NAME = "Nexus Optimizer"
APP_VERSION = "4.1.0"
APP_AUTHOR = "Artur Yurchuk"
APP_CREDIT = f"Crafted by {APP_AUTHOR}"

APPDATA_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "NexusOptimizer"
LOG_FILE = APPDATA_DIR / "nexus.log"

# Project addresses. Donation details are NOT stored in the program: payment
# methods change while an installed copy is updated rarely, and a wallet baked
# into it would one day belong to someone else. The source link is mandatory —
# the program is built with PyMuPDF under the AGPL-3.0.
PROJECT_SITE = "https://nexus.internetdeco.com/"
PROJECT_SUPPORT = "https://nexus.internetdeco.com/#support"
PROJECT_SOURCE = f"https://github.com/skin4ik123/NexusOptimizer/tree/v{APP_VERSION}"


def _early_lang() -> str:
    """Language before the settings are loaded.

    The splash screen and the crash dialog appear before settings.json is read,
    so they used to speak Russian even to someone who had chosen English.
    Reading the language directly costs one small file.
    """
    try:
        with open(APPDATA_DIR / "settings.json", encoding="utf-8") as fh:
            return "en" if json.load(fh).get("lang") == "en" else "ru"
    except Exception:
        return "ru"


BOOT_LANG = _early_lang()


def _setup_logging():
    """Лог в файл всегда; в консоль — только если она есть (не --windowed)."""
    handlers = []
    try:
        APPDATA_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(
            LOG_FILE, maxBytes=512 * 1024, backupCount=1, encoding="utf-8"))
    except Exception:
        pass
    if getattr(sys, "stderr", None):
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        handlers=handlers or None,
        format="[%(asctime)s] %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )


_setup_logging()
log = logging.getLogger("nexus")


def _log_exc(where: str, e: BaseException = None):
    """Логирование исключений вместо молчаливого pass."""
    if e is None:
        log.exception("%s", where)
    else:
        log.warning("%s: %s: %s", where, type(e).__name__, e)


def open_url(url: str) -> None:
    """Opens an address in the default browser.

    No confirmation is asked for: these addresses are written into the program
    itself, and the action was started by the person clicking a button.
    """
    try:
        os.startfile(url)
    except Exception as e:
        _log_exc("open_url", e)


def win_msgbox(text: str, title: str = APP_NAME, flags: int = 0x10):
    """Нативное окно Windows — работает даже когда Tk ещё/уже мёртв."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(text), title, flags)
    except Exception:
        pass


def _excepthook(etype, value, tb):
    try:
        log.error("UNCAUGHT: %s", "".join(traceback.format_exception(etype, value, tb)))
    except Exception:
        pass
    try:
        stop = globals().get("_BOOT_SPLASH_STOP")
        if stop is not None:
            stop.set()  # не оставлять заставку висеть поверх ошибки
    except Exception:
        pass
    try:
        # LANG is defined after this handler, so use it only once the
        # dictionaries exist; an early crash falls back to BOOT_LANG.
        lang = globals().get("LANG", BOOT_LANG)
        details = ("\n\nПодробности в логе:\n" if lang == "ru"
                   else "\n\nDetails in the log:\n")
        win_msgbox(f"{etype.__name__}: {value}{details}{LOG_FILE}")
    except Exception:
        pass


sys.excepthook = _excepthook
try:
    threading.excepthook = lambda a: log.error(
        "THREAD UNCAUGHT: %s",
        "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))
except Exception:
    pass


def is_frozen() -> bool:
    """PyInstaller, Nuitka и прочие frozen-сборки."""
    if getattr(sys, "frozen", False):
        return True
    if globals().get("__compiled__"):
        return True
    if getattr(sys, "__nuitka_binary_dir", None):
        return True
    # The native Windows launcher embeds CPython without setting sys.frozen.
    # Register the launcher itself with Explorer only for its bundled script.
    exe = os.path.abspath(sys.executable or "")
    if os.path.basename(exe).lower() == "nexusoptimizer.exe":
        entry = os.path.join(os.path.dirname(exe), "app", "NexusPDFOptimizer.py")
        return os.path.normcase(os.path.abspath(__file__)) == os.path.normcase(entry)
    return False


# ==================== интеграция с Проводником ====================
# Контекстное меню (только HKCU — без прав администратора) + один
# экземпляр приложения: повторный запуск передаёт пути в уже открытое
# окно через локальный сокет и сразу завершается. Так «выделил 20
# файлов → ПКМ → Сжать» превращается в одно окно со всеми файлами,
# а не в 20 копий программы.
#
# Windows 11: классические verb-пункты живут в «Показать дополнительные
# параметры» (Shift+F10). В новое компактное меню Microsoft пускает
# только подписанные MSIX-пакеты с COM-обработчиком IExplorerCommand,
# поэтому дополнительно регистрируемся в «Открыть с помощью» — этот
# раздел есть и в новом меню Win11.
#
# Блок расположен ДО тяжёлых импортов: процесс-пересыльщик завершается,
# не загружая Qt/PIL/fitz.

_SHELL_VERB = "NexusOptimizer.Compress"
_SHELL_PROGID = "NexusOptimizer.File"
_SHELL_APPKEY = "NexusOptimizer.exe"
_SHELL_EXTS_IMG = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp",
                   ".gif", ".jfif", ".jp2")
_SHELL_EXTS_VID = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv",
                   ".flv", ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".3gp")
_INSTANCE_FILE = APPDATA_DIR / "instance.json"
_SINGLE_MUTEX = None          # держим handle mutex до конца процесса
_IPC_QUEUE = queue.Queue()    # пути от других запусков → главное окно


def _shell_exts() -> list:
    """Все расширения для пунктов меню (HEIF — если модуль доступен)."""
    exts = [".pdf", *_SHELL_EXTS_IMG, *_SHELL_EXTS_VID]
    try:
        import importlib.util
        if importlib.util.find_spec("pillow_heif") is not None:
            exts += [".heic", ".heif", ".avif"]
    except Exception:
        pass
    return exts


def _shell_label() -> str:
    """Подпись пункта меню: всегда английская — по требованию заказчика
    программа распространяется установщиком на англоязычные машины."""
    return "Compress with Nexus Optimizer"


def _shell_command() -> str:
    exe = os.path.abspath(sys.executable)
    if is_frozen():
        return f'"{exe}" "%1"'
    return f'"{exe}" "{os.path.abspath(__file__)}" "%1"'


def _shell_applies_to() -> str:
    """AQS-фильтр для verb-а на ветке `*`: виден только у наших типов."""
    return " OR ".join('System.FileName:"*%s"' % e for e in _shell_exts())


def _win_build() -> int:
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


def _hkcu_menu_invisible() -> bool:
    """Windows 11 24H2+ (сборка 26100+) не показывает в меню Проводника
    пользовательские (HKCU) статические пункты — проверено вживую на
    26200: SystemFileAssociations, `*\\shell`, добавки к ProgID и
    Applications игнорируются все. Работают только HKLM и папка SendTo."""
    return _win_build() >= 26100


def _sendto_lnk_names() -> list:
    # первый — актуальное имя; русский вариант оставлен для зачистки
    # ярлыков, созданных ранними версиями
    return ["Compress with Nexus Optimizer.lnk", "Сжать в Nexus Optimizer.lnk"]


def _sendto_dir() -> Path:
    return (Path(os.environ.get("APPDATA", str(Path.home())))
            / "Microsoft" / "Windows" / "SendTo")


def _make_sendto_shortcut() -> bool:
    """Ярлык в «Отправить»: единственный per-user способ, который Windows
    11 24H2+ не фильтрует. Выделенные файлы приходят одним процессом."""
    label = _shell_label()
    lnk = _sendto_dir() / (label + ".lnk")
    exe = os.path.abspath(sys.executable)
    args = "" if is_frozen() else f'"{os.path.abspath(__file__)}"'
    try:
        for old in _sendto_lnk_names():  # не плодить два языка сразу
            p = _sendto_dir() / old
            if p.name != lnk.name and p.exists():
                p.unlink()
    except Exception:
        pass
    try:
        import comtypes.client as cc
        # dynamic=True: позднее связывание. Без него comtypes генерирует
        # обёртки библиотеки типов, а в собранной программе писать их некуда —
        # приходил «голый» IDispatch без .Save, и каждый раз срабатывал
        # запасной PowerShell (на офисных ПК его часто запрещают политики).
        ws = cc.CreateObject("WScript.Shell", dynamic=True)
        sc = ws.CreateShortcut(str(lnk))
        sc.TargetPath = exe
        if args:
            sc.Arguments = args
        sc.IconLocation = exe + ",0"
        sc.WorkingDirectory = os.path.dirname(exe)
        sc.Save()
        return True
    except Exception as e:
        _log_exc("sendto comtypes", e)
    try:  # запасной путь — PowerShell (есть на любой Windows 10/11)
        ps = ("$w = New-Object -ComObject WScript.Shell; "
              f"$s = $w.CreateShortcut('{lnk}'); "
              f"$s.TargetPath = '{exe}'; "
              + (f"$s.Arguments = '{args}'; " if args else "")
              + f"$s.IconLocation = '{exe},0'; $s.Save()")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       creationflags=CNW if "CNW" in globals() else 0,
                       timeout=30, check=True)
        return True
    except Exception as e:
        _log_exc("sendto powershell", e)
        return False


def _remove_sendto_shortcuts() -> None:
    for name in _sendto_lnk_names():
        try:
            p = _sendto_dir() / name
            if p.exists():
                p.unlink()
        except Exception:
            pass


def _reg_del_tree(root, sub) -> None:
    import winreg
    try:
        with winreg.OpenKey(root, sub, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as k:
            while True:
                try:
                    child = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _reg_del_tree(root, sub + "\\" + child)
    except FileNotFoundError:
        return
    try:
        winreg.DeleteKey(root, sub)
    except OSError:
        pass


def _shell_notify() -> None:
    """Попросить Проводник перечитать ассоциации (без перезапуска)."""
    try:
        import ctypes
        # SHCNE_ASSOCCHANGED, SHCNF_IDLIST
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x1000, None, None)
    except Exception:
        pass


def _write_menu_keys(root) -> None:
    """Ключи пункта «Сжать…» под данным корнем (HKCU или HKLM):
    один verb на ветке `*` с AppliesTo-фильтром + verb на папках.
    (Directory\\Background не трогаем: «сжать всё в текущей папке»
    слишком легко нажать случайно.)"""
    import winreg
    label, cmd = _shell_label(), _shell_command()
    exe = os.path.abspath(sys.executable)

    def put(path, value=None, name=None):
        k = winreg.CreateKeyEx(root, path, 0, winreg.KEY_WRITE)
        if value is not None:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        winreg.CloseKey(k)

    for base in ("Software\\Classes\\*\\shell\\" + _SHELL_VERB,
                 "Software\\Classes\\Directory\\shell\\" + _SHELL_VERB):
        put(base, label)
        put(base, exe, "Icon")
        # Player поднимает лимит выделения с ~15 до 100 файлов
        put(base, "Player", "MultiSelectModel")
        put(base + "\\command", cmd)
    put("Software\\Classes\\*\\shell\\" + _SHELL_VERB,
        _shell_applies_to(), "AppliesTo")


def _delete_menu_keys(root) -> None:
    _reg_del_tree(root, "Software\\Classes\\*\\shell\\" + _SHELL_VERB)
    _reg_del_tree(root, "Software\\Classes\\Directory\\shell\\" + _SHELL_VERB)


def register_context_menu() -> bool:
    """Пер-пользовательская часть: классический пункт (виден на Win10 и
    Win11 до 24H2), ярлык в «Отправить» (виден ВЕЗДЕ) и «Открыть с
    помощью» (старые сборки). Системную HKLM-часть для Win11 24H2+
    добавляет register_context_menu_hklm() под UAC."""
    try:
        import winreg
        hkcu = winreg.HKEY_CURRENT_USER
        exe = os.path.abspath(sys.executable)
        _write_menu_keys(hkcu)
        _make_sendto_shortcut()

        # подчистить пер-расширенные ключи старых версий (3.6.0)
        for e in _shell_exts():
            _reg_del_tree(hkcu, "Software\\Classes\\SystemFileAssociations\\"
                          + e + "\\shell\\" + _SHELL_VERB)

        def put(path, value=None, name=None):
            k = winreg.CreateKeyEx(hkcu, path, 0, winreg.KEY_WRITE)
            if value is not None:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
            winreg.CloseKey(k)

        # «Открыть с помощью» — только для фирменного exe: в dev-режиме
        # ключ назывался бы python.exe и перехватил бы чужие ассоциации.
        cmd = _shell_command()
        if is_frozen() and os.path.basename(exe).lower() == "nexusoptimizer.exe":
            app_k = "Software\\Classes\\Applications\\" + _SHELL_APPKEY
            put(app_k, APP_NAME, "FriendlyAppName")
            put(app_k + "\\DefaultIcon", exe)
            put(app_k + "\\shell\\open\\command", cmd)
            for e in _shell_exts():
                put(app_k + "\\SupportedTypes", "", e)
            pg = "Software\\Classes\\" + _SHELL_PROGID
            put(pg, APP_NAME)
            put(pg + "\\DefaultIcon", exe)
            put(pg + "\\shell\\open\\command", cmd)
            for e in _shell_exts():
                put("Software\\Classes\\" + e + "\\OpenWithProgids",
                    "", _SHELL_PROGID)

        _shell_notify()
        log.info("context menu registered -> %s", cmd)
        return True
    except Exception as e:
        _log_exc("register menu", e)
        return False


def register_context_menu_hklm() -> bool:
    """Системная часть (нужны права администратора): на Win11 24H2+
    только она видна в классическом меню. Вызов: --register-menu-hklm."""
    try:
        import winreg
        _write_menu_keys(winreg.HKEY_LOCAL_MACHINE)
        _shell_notify()
        log.info("context menu registered in HKLM")
        return True
    except Exception as e:
        _log_exc("register menu hklm", e)
        return False


def unregister_context_menu_hklm() -> bool:
    try:
        import winreg
        _delete_menu_keys(winreg.HKEY_LOCAL_MACHINE)
        _shell_notify()
        log.info("context menu removed from HKLM")
        return True
    except Exception as e:
        _log_exc("unregister menu hklm", e)
        return False


def _elevate_menu_flag(flag: str) -> None:
    """Запустить себя с повышением прав для HKLM-части (запрос UAC).
    Отказ пользователя не ошибка: остаются «Отправить» и HKCU-ключи."""
    try:
        import ctypes
        exe = os.path.abspath(sys.executable)
        params = flag if is_frozen() else f'"{os.path.abspath(__file__)}" {flag}'
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, None, 0)
        log.info("elevate %s rc=%s", flag, rc)
    except Exception as e:
        _log_exc("elevate menu", e)


def unregister_context_menu() -> bool:
    """Убрать пер-пользовательские ключи, ярлык «Отправить» и, если есть
    права, HKLM-часть; чужие OpenWithProgids не трогаем."""
    try:
        import winreg
        hkcu = winreg.HKEY_CURRENT_USER
        _delete_menu_keys(hkcu)
        _remove_sendto_shortcuts()
        for e in _shell_exts() + [".heic", ".heif", ".avif"]:
            _reg_del_tree(hkcu, "Software\\Classes\\SystemFileAssociations\\"
                          + e + "\\shell\\" + _SHELL_VERB)
            try:
                with winreg.OpenKey(hkcu, "Software\\Classes\\" + e
                                    + "\\OpenWithProgids", 0,
                                    winreg.KEY_WRITE) as k:
                    winreg.DeleteValue(k, _SHELL_PROGID)
            except OSError:
                pass
        _reg_del_tree(hkcu,
                      "Software\\Classes\\Applications\\" + _SHELL_APPKEY)
        _reg_del_tree(hkcu, "Software\\Classes\\" + _SHELL_PROGID)
        try:  # сработает, только если процесс уже с правами админа
            _delete_menu_keys(winreg.HKEY_LOCAL_MACHINE)
        except Exception:
            pass
        _shell_notify()
        log.info("context menu unregistered")
        return True
    except Exception as e:
        _log_exc("unregister menu", e)
        return False


def _menu_key_exists(root) -> bool:
    import winreg
    try:
        with winreg.OpenKey(root, "Software\\Classes\\*\\shell\\"
                            + _SHELL_VERB):
            return True
    except OSError:
        return False


def is_context_menu_registered() -> bool:
    try:
        import winreg
        return (_menu_key_exists(winreg.HKEY_CURRENT_USER)
                or _menu_key_exists(winreg.HKEY_LOCAL_MACHINE))
    except Exception:
        return False


def context_menu_health_check() -> None:
    """После обновления/переноса exe пер-пользовательская часть меню
    чинит сама себя (HKLM не трогаем — не выпрашивать UAC на старте)."""
    if not is_frozen():
        return
    try:
        import winreg
        if not _menu_key_exists(winreg.HKEY_CURRENT_USER):
            return
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            "Software\\Classes\\*\\shell\\" + _SHELL_VERB
                            + "\\command") as k:
            stored = winreg.QueryValueEx(k, None)[0]
        if str(stored).strip().lower() != _shell_command().strip().lower():
            register_context_menu()
    except Exception as e:
        _log_exc("menu health", e)


# ---- один экземпляр + передача путей через локальный сокет ----

def _single_instance_acquire() -> bool:
    """True — мы первый экземпляр; False — программа уже запущена."""
    global _SINGLE_MUTEX
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.CreateMutexW(None, False, "Local\\NexusOptimizer.Single")
        if not h:
            return True
        if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(h)
            return False
        _SINGLE_MUTEX = h
        return True
    except Exception:
        return True


def _forward_to_running(paths, tries=40) -> bool:
    """Отдать пути работающему экземпляру. Ретраи покрывают момент,
    когда главный процесс ещё стартует и сокет не поднят (до ~10 с)."""
    payload = (json.dumps({"paths": [os.path.abspath(p) for p in paths],
                           "activate": True}) + "\n").encode("utf-8")
    for _ in range(tries):
        try:
            with open(_INSTANCE_FILE, "r", encoding="utf-8") as f:
                port = int(json.load(f)["port"])
            with socket.create_connection(("127.0.0.1", port),
                                          timeout=1.0) as c:
                c.settimeout(3.0)
                c.sendall(payload)
                if c.recv(4)[:2] == b"OK":
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _start_instance_server() -> None:
    """Главный экземпляр: слушаем 127.0.0.1 и складываем пути в очередь."""
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)
        port = srv.getsockname()[1]
        tmp = str(_INSTANCE_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"port": port, "pid": os.getpid()}, f)
        os.replace(tmp, _INSTANCE_FILE)
    except Exception as e:
        _log_exc("ipc server", e)
        return

    def _cleanup():
        try:
            srv.close()
        except Exception:
            pass
        try:  # файл удаляем только если он наш (и только закрыв его:
            # Windows не удаляет открытые файлы)
            with open(_INSTANCE_FILE, "r", encoding="utf-8") as f:
                mine = int(json.load(f).get("pid", -1)) == os.getpid()
            if mine:
                os.unlink(_INSTANCE_FILE)
        except Exception:
            pass

    atexit.register(_cleanup)

    def _serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return  # сокет закрыт при выходе
            try:
                conn.settimeout(3)
                buf = b""
                while b"\n" not in buf and len(buf) < (1 << 20):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                _IPC_QUEUE.put(json.loads(buf.decode("utf-8")))
                conn.sendall(b"OK")
            except Exception as e:
                _log_exc("ipc msg", e)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    threading.Thread(target=_serve, daemon=True, name="ipc").start()
    log.info("ipc listening on port %s", port)


def _early_shell_cli() -> None:
    """Флаги регистрации меню (для установщика и деинсталлятора).
    Выполняется до одноэкземплярной логики и до тяжёлых импортов.
    *-hklm-варианты запускаются установщиком/настройками с повышением
    прав (Verb runas): на Win11 24H2+ виден только системный пункт."""
    args = sys.argv[1:]
    if "--register-menu-hklm" in args:
        os._exit(0 if register_context_menu_hklm() else 1)
    if "--unregister-menu-hklm" in args:
        os._exit(0 if unregister_context_menu_hklm() else 1)
    if "--register-menu" in args or "--unregister-menu" in args:
        ok = (register_context_menu() if "--register-menu" in args
              else unregister_context_menu())
        os._exit(0 if ok else 1)


_early_shell_cli()

# пути из командной строки (контекстное меню передаёт по одному на процесс)
_CLI_PATHS = [a for a in sys.argv[1:] if not a.startswith("-")]

# один экземпляр — только во frozen-сборке (dev-запуски и smoke-тесты
# не мешают друг другу). NEXUS_MULTI=1 принудительно разрешает копии.
if ((is_frozen() or os.environ.get("NEXUS_SINGLE") == "1")
        and not _PDF_WORKER_MODE
        and os.environ.get("NEXUS_MULTI") != "1"
        and not _single_instance_acquire()):
    if _forward_to_running(_CLI_PATHS):
        os._exit(0)
    # главное окно не ответило (зависло?) — работаем отдельной копией


def _die(msg: str):
    log.error("FATAL: %s", msg)
    if getattr(sys, "stdout", None):
        print(msg)
        try:
            input("Press Enter...")
        except Exception:
            pass
    else:
        win_msgbox(msg)
    sys.exit(1)



try:
    from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
    Image.MAX_IMAGE_PIXELS = 250_000_000
except ImportError:
    _die("Не установлен pillow:  pip install pillow")

# HEIC/HEIF/AVIF (фото со смартфонов) — опционально, но кладётся в сборку
HAS_HEIF = False
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HAS_HEIF = True
except Exception as e:
    _log_exc("pillow_heif", e)


class _LazyMod:
    """Импорт модуля только при первом обращении — быстрее старт UI."""

    def __init__(self, name: str):
        self._name = name
        self._mod = None
        self._failed = False

    def _load(self):
        if self._failed:
            return None
        if self._mod is None:
            try:
                self._mod = __import__(self._name)
            except ImportError as e:
                self._failed = True
                _log_exc(f"lazy import {self._name}", e)
                return None
        return self._mod

    def __bool__(self):
        return self._load() is not None

    def __getattr__(self, item):
        mod = self._load()
        if mod is None:
            raise AttributeError(self._name)
        return getattr(mod, item)


# PyMuPDF 2 deprecates the "fitz" module name
fitz = _LazyMod("pymupdf")
pikepdf = _LazyMod("pikepdf")


try:
    import winsound
    HAS_SOUND = True
except ImportError:
    HAS_SOUND = False

# -------------------- i18n --------------------
LANG = BOOT_LANG  # runtime, loaded from settings

TRANSLATIONS = {
    "ru": {
        "pdf": "PDF",
        "photo": "Фото",
        "video": "Видео",
        "scanner": "Сканер",
        "history": "История операций",
        "ffmpeg_ok": "FFmpeg: найден",
        "ffmpeg_no": "FFmpeg: не найден (нужен для видео)",
        "ready": "Готов",
        "theme": "Тема",
        "th_dark": "Тёмная",
        "th_light": "Светлая",
        "ctx_menu": "Пункт «Compress» в меню Проводника",
        "ctx_hint": "Win11: в «Показать дополнительные параметры»;\nна 24H2+ нужен один запрос UAC, плюс всегда\nдоступно через «Отправить»",
        "ctx_fail": "Не удалось изменить меню Проводника.\nПодробности в логе.",
        "add_files": "Добавить файлы",
        "remove": "Убрать из списка",
        "stop": "Остановить",
        "stopping": "Остановка...",
        "stopped": "Остановлено",
        "done": "Готово",
        "error": "Ошибка",
        "history_title": "История операций",
        "history_empty": "История пуста",
        "history_open": "Открыть папку",
        "history_clear": "Очистить историю",
        "scan_kind_twain32": "TWAIN 32-бит",
        "scan_settings": "Параметры сканирования",
        "scan_use_ui": "Настраивать в окне сканера",
        "scan_hint_ui": "Разрешение, цвет и подачу бумаги выберите\nв окне сканера — оно откроется по кнопке",
        "scan_source": "Подача",
        "scan_src_flatbed": "Стекло (планшет)",
        "scan_src_feeder": "Автоподатчик",
        "scan_src_duplex": "Податчик, 2 стороны",
        "scan_color": "Цвет",
        "scan_col_color": "Цветной",
        "scan_col_gray": "Оттенки серого",
        "scan_col_bw": "Чёрно-белый",
        "scan_dpi": "Разрешение",
        "scan_paper": "Формат",
        "scan_pap_auto": "Вся область сканера",
        "scan_after": "После сканирования",
        "scan_deskew": "Выравнивать перекошенные страницы",
        "scan_skip_blank": "Пропускать пустые листы (автоподатчик)",
        "scan_select_all": "Выбрать все",
        "scan_help": "1) Выберите сканер и параметры слева\n2) «Сканировать» — страницы появляются по мере сканирования\n3) Щелчок выбирает страницу (Ctrl — добавить, Shift — диапазон, Ctrl+A — все), ↺ ↻ на карточке поворачивают её. Перетаскивание меняет порядок, за окно — экспортирует страницы\n4) Сохраните одним PDF или картинками JPG. Экспортируйте нужные страницы перед закрытием",
        "scan_searching": "Поиск сканеров…",
        "scan_found": "Найдено сканеров: {n}",
        "scan_no_devices": "Сканеры не найдены. Включите сканер, проверьте кабель или сеть и нажмите «Обновить список».",
        "scan_pick_device": "Выберите сканер в списке слева",
        "scan_cancel": "Остановить",
        "scan_st_opening": "Подключение к сканеру…",
        "scan_st_waiting_ui": "Открыто окно сканера…",
        "scan_st_scanning": "Сканирование… получено изображений: {n}",
        "scan_st_scanning0": "Сканирование…",
        "scan_page_n": "страница {n}",
        "scan_done_n": "Отсканировано страниц: {n}",
        "scan_blank_n": "пустых пропущено: {n}",
        "scan_straight_n": "выровнено: {n}",
        "scan_kept_n": "Уже полученные страницы сохранены: {n}",
        "scan_cancelled": "Сканирование остановлено",
        "scan_blank_skipped": "пустой лист пропущен",
        "scan_no_pages_came": "Сканер не прислал ни одной страницы",
        "scan_restored": "Восстановлены страницы незавершённого сеанса: {n}",
        "select_pages_first": "Сначала выберите страницы — щелчком по ним",
        "scan_warn_ui_required": "Этот сканер работает только через своё окно — оно открыто.",
        "scan_warn_no_duplex": "Сканер не умеет сканировать обе стороны — отсканирована одна.",
        "scan_warn_color_substituted": "Сканер не поддерживает выбранный цвет — программа привела страницы к нему сама.",
        "scan_warn_resolution_refused": "Сканер не принял разрешение — использовано {dpi} dpi.",
        "scan_err_helpers_missing": "Компонент сканирования не найден. Переустановите программу.",
        "scan_err_dsm_missing": "Не найден менеджер TWAIN. Переустановите программу.",
        "scan_err_no_device": "Сканер не найден. Проверьте, что он включён и подключён, и обновите список.",
        "scan_err_device_busy": "Сканер занят другой программой или другим пользователем. Закройте её и повторите.",
        "scan_err_device_offline": "Сканер не отвечает. Проверьте питание и кабель (или сеть).",
        "scan_err_device_open_failed": "Не удалось подключиться к сканеру. Проверьте, что он включён, или переустановите его драйвер.",
        "scan_err_paper_jam": "Замятие бумаги. Извлеките лист и нажмите «Сканировать» ещё раз.",
        "scan_err_double_feed": "Податчик захватил несколько листов сразу. Разложите стопку и повторите.",
        "scan_err_feeder_empty": "В автоподатчике нет бумаги.",
        "scan_err_no_feeder": "У этого сканера нет автоподатчика — выберите подачу «Стекло».",
        "scan_err_simplex_refused": "Драйвер не отключил сканирование двух сторон. Сканирование остановлено; проверьте настройки драйвера Epson.",
        "scan_err_cover_open": "Открыта крышка сканера.",
        "scan_err_warming_up": "Сканер прогревается — повторите через минуту.",
        "scan_err_paper_problem": "Проблема с бумагой в податчике — проверьте лоток.",
        "scan_err_user_intervention": "Сканер просит внимания — проверьте его панель.",
        "scan_err_communication": "Связь со сканером прервалась. Проверьте кабель или сеть.",
        "scan_err_bad_setting": "Сканер не принял эти параметры — попробуйте другое разрешение или цвет.",
        "scan_err_access_denied": "Нет доступа к сканеру.",
        "scan_err_wia_unavailable": "Служба Windows для сканеров (WIA) недоступна на этом компьютере.",
        "scan_err_wia_service": "Не запущена служба «Служба загрузки изображений Windows (WIA)». Включите её в «Службах» Windows.",
        "scan_err_out_of_memory": "Не хватило памяти для страницы — уменьшите разрешение.",
        "scan_err_driver_error": "Драйвер сканера сообщил об ошибке.",
        "scan_err_driver_crashed": "Драйвер сканера аварийно завершился. Программа продолжает работу.",
        "scan_err_timeout": "Сканер перестал отвечать — сканирование остановлено.",
        "scan_err_internal": "Ошибка сканирования — подробности в журнале программы.",
        "scan_pages": "Отсканированные страницы",
        "scan_btn": "Сканировать",
        "save_pdf": "Сохранить PDF",
        "save_jpg": "Сохранить JPG",
        "compress_doc": "Сжимать документ",
        "folder": "Папка сохранения",
        "refresh_dev": "Обновить список",
        "remove_sel": "Убрать выбранные",
        "clear_list": "Очистить список",
        "hotkeys": "Горячие клавиши",
        "hotkeys_list": "F2 или Ctrl+Shift+S — сканировать (на странице «Сканер») · Ctrl+Enter — начать · Ctrl+O — добавить файлы · Delete — убрать выбранное · Ctrl+Delete или Ctrl+Shift+N — очистить список · Ctrl+A — выбрать всё · Esc — остановить",
        "comp_settings": "Сжатие при сохранении",
        "gray_pdf": "Серый режим (PDF)",
        "gray_scan_pdf": "Серый режим (для сканов PDF)",
        "all_cores": "Все ядра CPU",
        "save_original": "Сохранить оригинал в папку original",
        "compress_selected_pdf": "Сжать выбранные PDF",
        "compress_selected_photo": "Сжать выбранные фото",
        "compress_selected_video": "Сжать выбранные видео",
        "merge_pdf": "Объединить в один PDF",
        "preset": "Профиль",
        "codec": "Кодек",
        "container": "Контейнер",
        "encode_speed": "Скорость кодирования",
        "max_height": "Макс. высота (0=как есть)",
        "audio_kbps": "Аудио кбит/с (0=без звука)",
        "filename_template": "Имя сжатого файла",
        "name_hint": "пусто = как оригинал | {name} {date} {time}",
        "video_hint": "AVI→только H.264 | WebM→VP9/AV1 | CRF меньше = лучше качество",
        "smart_pdf": "Умный (рекомендуется)",
        "aggressive": "Агрессивный",
        "max_compress": "Максимальный",
        "balanced": "Сбалансированный",
        "quality": "Качество",
        "custom": "Свои",
        "waiting": "Ожидание...",
        "disk_low": "Мало места на диске",
        "clear_pages_q": "Очистить список страниц?",
        "structure_only": "Только структура PDF",
        "images_only": "Сильнее картинки",
        "workers": "Потоков",
        "pdf_files": "PDF-файлы и папки",
        "photo_files": "Фото и папки",
        "video_files": "Видеофайлы и папки",
        "quality_short": "Кач.",
        "photo_dpi": "DPI фото",
        "text_layer_hint": "Текст на белой бумаге хранится отдельным чётким слоем до 300 dpi; DPI и качество — для фото и фона.",
        "pdf_note_text": "текст {dpi} dpi",
        "pdf_note_bg": "фон {dpi} dpi",
        "pdf_note_pictures": "картинки {dpi} dpi",
        "photo_quality": "Качество (чем меньше — тем сильнее сжатие)",
        "format": "Формат",
        "max_side": "Макс. ширина/высота (пиксели)",
        "no_resize": "0 = не менять размер",
        "smart_photo": "Авто-режим (фото/скрин)",
        "ready_profile": "Готовый профиль",
        "no_files": "Нет файлов",
        "add_pdfs": "Добавьте PDF-файлы",
        "add_photos": "Добавьте фото",
        "add_videos": "Добавьте видео",
        "pdf_created": "PDF создан:",
        "ffmpeg_missing": "FFmpeg не найден.\n\nПересоберите приложение с imageio-ffmpeg\nили скачайте https://www.gyan.dev/ffmpeg/builds/\nи добавьте bin в PATH.",
        "no_pages": "Нет страниц.",
        "no_pages_scan": "Нет страниц. Нажмите «Сканировать».",
        "aggressive_scans": "Агрессивный (сканы)",
        "max_compression": "Максимальное сжатие",
        "high_quality": "Высокое качество",
        "custom_params": "Свои параметры",
        "balance": "Баланс",
        # --- новые ключи v3 ---
        "out_dir": "Папка результата",
        "out_same": "пусто = рядом с исходником",
        "recurse": "Включая подпапки",
        "auto": "Авто",
        "hw_accel": "GPU-ускорение (если доступно)",
        "hw_found": "GPU-кодировщик: ",
        "hw_none": "GPU-кодировщик не найден — кодирование на CPU",
        "hw_fallback": "GPU не справился — повтор на CPU…",
        "open_after": "Открывать папку после сохранения",
        "sound_done": "Звук по завершении",
        "outdir_note": "Результат в отдельную папку — оригиналы остаются на месте",
        "err_not_found": "Файл не найден",
        "err_empty": "пустой файл",
        "err_too_long": "путь слишком длинный",
        "err_no_space": "Мало места на диске",
        "err_no_ffmpeg": "FFmpeg не найден",
        "err_protected": "PDF защищён паролем — сжатие невозможно",
        "err_same_file": "Исходный файл и результат должны иметь разные имена.",
        "err_no_gain": "Почти без выигрыша — оригинал не тронут",
        "err_bad_result": "Результат не прошёл проверку — оригинал не тронут",
        "err_no_access": "Нет доступа к файлу",
        "err_pymupdf": "Нужен PyMuPDF",
        "err_no_write": "Нет прав на запись в папку",
        "err_dir": "Папка недоступна",
        "err_add_pdf": "Не удалось добавить PDF",
        "err_add_pages": "Не удалось добавить ни одной страницы",
        "single_pdf_note": "один файл → изображения обрабатываются параллельно",
        "encoding_one": "Кодирую: ",
        "run_parallel": "Параллельно: ",
        "no_avail_files": "Нет доступных файлов для обработки",
        "imgp_max": "Макс. сжатие (800px, q55)",
        "imgp_msg": "Для мессенджеров (1280px, q65)",
        "imgp_bal": "Баланс (1200px, q75)",
        "imgp_good": "Хорошее качество (1600px, q82)",
        "imgp_high": "Высокое качество (2048px, q88)",
        "imgp_keep": "Без изменения размера",
        "vidp_arch_max": "H.264 архив макс. (CRF 32, 720p)",
        "vidp_strong": "H.264 сильное сжатие (CRF 28, 720p)",
        "vidp_compact": "H.264 компактный (CRF 26)",
        "vidp_work": "H.264 рабочий (CRF 24)",
        "vidp_quality": "H.264 качество (CRF 20)",
        "vidp_h265_arch": "H.265 архив (CRF 30, 720p)",
        "vidp_h265_eff": "H.265 эффективный (CRF 26)",
        "vidp_av1": "AV1 макс. эффективность",
        "vidp_vp9": "VP9 WebM",
        # --- v3.1: сайдбар и настройки ---
        "settings": "Настройки",
        "language": "Язык",
        "more_settings": "Ещё настройки",
        "more_pdf": "имя файла, папка результата, оригиналы, потоки",
        "more_img": "качество, формат, размер, имя, папка",
        "more_vid": "кодек, CRF, звук, имя, папка",
        "empty_files_hint": "Здесь пока пусто\nПеретащите файлы или папку — или нажмите «Добавить файлы»",
        "drop_strip": "Перетащите файлы в любое место окна  ·  Ctrl+O — добавить",
        "hint_start": "Ctrl+Enter — старт",
        "stop_esc": "Стоп · Esc",
        "sort_added": "По добавлению",
        "sort_name": "По имени",
        "sort_size": "По размеру",
        "empty_pages_hint": "Нажмите «Сканировать» —\nстраницы появятся здесь\n\nили перетащите сюда картинки",
        "history_empty_hint": "Здесь появятся выполненные операции",
        # --- v3.2: строки-карточки, сводка, тосты ---
        "queued": "в очереди",
        "sum_idle": "Файлов: {n} · {size}",
        "sum_idle_est": "Файлов: {n} · {size} → ≈ {est}",
        "sum_run": "Готово {done}/{total} · −{size}",
        "sum_done": "Готово {ok}/{total} · сэкономлено {size}",
        "toast_done": "Готово · {ok}/{total} · −{size}",
        "total_saved": "сэкономлено за всё время",
        "files_done": "файлов сжато",
        "operations": "операций",
        "today": "Сегодня",
        "yesterday": "Вчера",
        "skipped_n": "пропущено {n}",
        # --- v3.7: поддержка проекта и исходный код ---
        "support": "Поддержать",
        "support_title": "Поддержать проект",
        "support_text": "Nexus Optimizer бесплатен и таким останется: "
                        "без подписки, без платной версии и без рекламы.\n\n"
                        "Если программа сэкономила вам время — кофе будет честным обменом.",
        "support_open": "Открыть страницу поддержки",
        "source_code": "Исходный код",
        "source_hint": "Программа свободная, под лицензией AGPL-3.0",
        "close": "Закрыть",
        "fallback_single": "→ в один поток",
    },
    "en": {
        "pdf": "PDF",
        "photo": "Photos",
        "video": "Video",
        "scanner": "Scanner",
        "history": "History",
        "ffmpeg_ok": "FFmpeg: found",
        "ffmpeg_no": "FFmpeg: not found (required for video)",
        "ready": "Ready",
        "theme": "Theme",
        "th_dark": "Dark",
        "th_light": "Light",
        "ctx_menu": "“Compress” in Explorer context menu",
        "ctx_hint": "Win11: under “Show more options”;\non 24H2+ one UAC prompt is needed, plus\nalways available via “Send to”",
        "ctx_fail": "Could not update the Explorer menu.\nSee log for details.",
        "add_files": "Add files",
        "remove": "Remove",
        "stop": "Stop",
        "stopping": "Stopping...",
        "stopped": "Stopped",
        "done": "Done",
        "error": "Error",
        "history_title": "Operation history",
        "history_empty": "History is empty",
        "history_open": "Open folder",
        "history_clear": "Clear history",
        "scan_kind_twain32": "TWAIN 32-bit",
        "scan_settings": "Scan settings",
        "scan_use_ui": "Set up in the scanner's window",
        "scan_hint_ui": "Choose resolution, colour and paper source\nin the scanner's window — it opens on Scan",
        "scan_source": "Source",
        "scan_src_flatbed": "Glass (flatbed)",
        "scan_src_feeder": "Document feeder",
        "scan_src_duplex": "Feeder, both sides",
        "scan_color": "Colour",
        "scan_col_color": "Colour",
        "scan_col_gray": "Greyscale",
        "scan_col_bw": "Black and white",
        "scan_dpi": "Resolution",
        "scan_paper": "Paper",
        "scan_pap_auto": "Whole scan area",
        "scan_after": "After scanning",
        "scan_deskew": "Straighten skewed pages",
        "scan_skip_blank": "Skip blank sheets (feeder)",
        "scan_select_all": "Select all",
        "scan_help": "1) Pick a scanner and settings on the left\n2) Scan — pages appear as they are scanned\n3) Click selects a page (Ctrl adds, Shift selects a range, Ctrl+A all), ↺ ↻ on a card rotate it. Drag to reorder, drag out of the window to export pages\n4) Save as one PDF or as JPG images. Export the pages you want to keep before closing",
        "scan_searching": "Looking for scanners…",
        "scan_found": "Scanners found: {n}",
        "scan_no_devices": "No scanners found. Turn the scanner on, check the cable or network and click Refresh list.",
        "scan_pick_device": "Pick a scanner in the list on the left",
        "scan_cancel": "Stop",
        "scan_st_opening": "Connecting to the scanner…",
        "scan_st_waiting_ui": "The scanner's window is open…",
        "scan_st_scanning": "Scanning… images received: {n}",
        "scan_st_scanning0": "Scanning…",
        "scan_page_n": "page {n}",
        "scan_done_n": "Pages scanned: {n}",
        "scan_blank_n": "blank skipped: {n}",
        "scan_straight_n": "straightened: {n}",
        "scan_kept_n": "Pages received so far are kept: {n}",
        "scan_cancelled": "Scanning stopped",
        "scan_blank_skipped": "blank sheet skipped",
        "scan_no_pages_came": "The scanner sent no pages",
        "scan_restored": "Recovered pages from an interrupted session: {n}",
        "select_pages_first": "Select pages first — click on them",
        "scan_warn_ui_required": "This scanner only works through its own window — it is open.",
        "scan_warn_no_duplex": "The scanner cannot scan both sides — one side was scanned.",
        "scan_warn_color_substituted": "The scanner does not offer the chosen colour mode — the pages were converted by the program.",
        "scan_warn_resolution_refused": "The scanner refused the resolution — {dpi} dpi was used.",
        "scan_err_helpers_missing": "The scanning component is missing. Reinstall the program.",
        "scan_err_dsm_missing": "The TWAIN manager is missing. Reinstall the program.",
        "scan_err_no_device": "Scanner not found. Check that it is on and connected, then refresh the list.",
        "scan_err_device_busy": "The scanner is busy with another program or user. Close it and try again.",
        "scan_err_device_offline": "The scanner does not respond. Check its power and cable (or network).",
        "scan_err_device_open_failed": "Could not connect to the scanner. Check that it is on, or reinstall its driver.",
        "scan_err_paper_jam": "Paper jam. Remove the sheet and click Scan again.",
        "scan_err_double_feed": "The feeder took several sheets at once. Fan the stack and try again.",
        "scan_err_feeder_empty": "The document feeder is empty.",
        "scan_err_no_feeder": "This scanner has no document feeder — choose Glass as the source.",
        "scan_err_simplex_refused": "The driver did not turn off duplex. Scanning was stopped; check the scanner driver settings.",
        "scan_err_cover_open": "The scanner cover is open.",
        "scan_err_warming_up": "The scanner is warming up — try again in a minute.",
        "scan_err_paper_problem": "Paper problem in the feeder — check the tray.",
        "scan_err_user_intervention": "The scanner needs attention — check its panel.",
        "scan_err_communication": "The connection to the scanner was lost. Check the cable or network.",
        "scan_err_bad_setting": "The scanner refused these settings — try another resolution or colour mode.",
        "scan_err_access_denied": "Access to the scanner was denied.",
        "scan_err_wia_unavailable": "The Windows scanner service (WIA) is not available on this computer.",
        "scan_err_wia_service": "The Windows Image Acquisition (WIA) service is not running. Start it in Windows Services.",
        "scan_err_out_of_memory": "Not enough memory for the page — lower the resolution.",
        "scan_err_driver_error": "The scanner driver reported an error.",
        "scan_err_driver_crashed": "The scanner driver crashed. The program keeps running.",
        "scan_err_timeout": "The scanner stopped responding — scanning was stopped.",
        "scan_err_internal": "Scanning failed — details are in the program log.",
        "scan_pages": "Scanned pages",
        "scan_btn": "Scan",
        "save_pdf": "Save PDF",
        "save_jpg": "Save JPG",
        "compress_doc": "Compress document",
        "folder": "Output folder",
        "refresh_dev": "Refresh list",
        "remove_sel": "Remove selected",
        "clear_list": "Clear list",
        "hotkeys": "Keyboard shortcuts",
        "hotkeys_list": "F2 or Ctrl+Shift+S — scan (on the Scanner page) · Ctrl+Enter — start · Ctrl+O — add files · Delete — remove selected · Ctrl+Delete or Ctrl+Shift+N — clear the list · Ctrl+A — select all · Esc — stop",
        "comp_settings": "Compression on save",
        "gray_pdf": "Grayscale (PDF)",
        "gray_scan_pdf": "Grayscale (for scanned PDFs)",
        "all_cores": "All CPU cores",
        "save_original": "Move originals to original/",
        "compress_selected_pdf": "Compress selected PDFs",
        "compress_selected_photo": "Compress selected photos",
        "compress_selected_video": "Compress selected videos",
        "merge_pdf": "Merge into one PDF",
        "preset": "Preset",
        "codec": "Codec",
        "container": "Container",
        "encode_speed": "Encode speed",
        "max_height": "Max height (0=keep)",
        "audio_kbps": "Audio kbps (0=mute)",
        "filename_template": "Output name template",
        "name_hint": "empty = original name | {name} {date} {time}",
        "video_hint": "AVI→H.264 only | WebM→VP9/AV1 | lower CRF = better quality",
        "smart_pdf": "Smart (recommended)",
        "aggressive": "Aggressive",
        "max_compress": "Maximum",
        "balanced": "Balanced",
        "quality": "Quality",
        "custom": "Custom",
        "waiting": "Waiting...",
        "disk_low": "Not enough disk space",
        "clear_pages_q": "Clear scanned pages list?",
        "structure_only": "PDF structure only",
        "images_only": "Compress images harder",
        "workers": "Workers",
        "pdf_files": "PDF files and folders",
        "photo_files": "Photos and folders",
        "video_files": "Video files and folders",
        "quality_short": "Qual.",
        "photo_dpi": "Photo DPI",
        "text_layer_hint": "Text on white paper is kept as a separate crisp layer up to 300 dpi; DPI and quality apply to photos and the background.",
        "pdf_note_text": "text {dpi} dpi",
        "pdf_note_bg": "background {dpi} dpi",
        "pdf_note_pictures": "pictures {dpi} dpi",
        "photo_quality": "Quality (lower = stronger compression)",
        "format": "Format",
        "max_side": "Max width/height (px)",
        "no_resize": "0 = do not resize",
        "smart_photo": "Auto mode (photo/screenshot)",
        "ready_profile": "Preset profile",
        "no_files": "No files",
        "add_pdfs": "Add PDF files",
        "add_photos": "Add photos",
        "add_videos": "Add videos",
        "pdf_created": "PDF created:",
        "ffmpeg_missing": "FFmpeg not found.\n\nRebuild the app with imageio-ffmpeg\nor download https://www.gyan.dev/ffmpeg/builds/\nand add bin to PATH.",
        "no_pages": "No pages.",
        "no_pages_scan": "No pages. Click Scan first.",
        "aggressive_scans": "Aggressive (scans)",
        "max_compression": "Maximum compression",
        "high_quality": "High quality",
        "custom_params": "Custom settings",
        "balance": "Balance",
        # --- new v3 keys ---
        "out_dir": "Output folder",
        "out_same": "empty = next to the source file",
        "recurse": "Include subfolders",
        "auto": "Auto",
        "hw_accel": "GPU acceleration (if available)",
        "hw_found": "GPU encoder: ",
        "hw_none": "No GPU encoder found — using CPU",
        "hw_fallback": "GPU failed — retrying on CPU…",
        "open_after": "Open folder after saving",
        "sound_done": "Sound when done",
        "outdir_note": "Output goes to a separate folder — originals stay in place",
        "err_not_found": "File not found",
        "err_empty": "empty file",
        "err_too_long": "path too long",
        "err_no_space": "Not enough disk space",
        "err_no_ffmpeg": "FFmpeg not found",
        "err_protected": "PDF is password-protected",
        "err_same_file": "The source and output must have different file names.",
        "err_no_gain": "No real gain — original kept",
        "err_bad_result": "The result failed verification — original kept",
        "err_no_access": "Access denied",
        "err_pymupdf": "PyMuPDF is required",
        "err_no_write": "No write permission for the folder",
        "err_dir": "Folder unavailable",
        "err_add_pdf": "Could not add PDF",
        "err_add_pages": "Could not add any pages",
        "single_pdf_note": "single file → images processed in parallel",
        "encoding_one": "Encoding: ",
        "run_parallel": "In parallel: ",
        "no_avail_files": "No processable files",
        "imgp_max": "Max compression (800px, q55)",
        "imgp_msg": "Messengers (1280px, q65)",
        "imgp_bal": "Balanced (1200px, q75)",
        "imgp_good": "Good quality (1600px, q82)",
        "imgp_high": "High quality (2048px, q88)",
        "imgp_keep": "Keep original size",
        "vidp_arch_max": "H.264 max archive (CRF 32, 720p)",
        "vidp_strong": "H.264 strong (CRF 28, 720p)",
        "vidp_compact": "H.264 compact (CRF 26)",
        "vidp_work": "H.264 standard (CRF 24)",
        "vidp_quality": "H.264 quality (CRF 20)",
        "vidp_h265_arch": "H.265 archive (CRF 30, 720p)",
        "vidp_h265_eff": "H.265 efficient (CRF 26)",
        "vidp_av1": "AV1 max efficiency",
        "vidp_vp9": "VP9 WebM",
        # --- v3.1: sidebar and settings ---
        "settings": "Settings",
        "language": "Language",
        "more_settings": "More settings",
        "more_pdf": "file name, output folder, originals, workers",
        "more_img": "quality, format, size, name, folder",
        "more_vid": "codec, CRF, audio, name, folder",
        "empty_files_hint": "Nothing here yet\nDrop files or a folder — or click Add files",
        "drop_strip": "Drop files anywhere in the window  ·  Ctrl+O — add",
        "hint_start": "Ctrl+Enter — start",
        "stop_esc": "Stop · Esc",
        "sort_added": "By added",
        "sort_name": "By name",
        "sort_size": "By size",
        "empty_pages_hint": "Click Scan —\npages will appear here\n\nor drop pictures here",
        "history_empty_hint": "Finished operations will appear here",
        # --- v3.2: file cards, summary, toasts ---
        "queued": "queued",
        "sum_idle": "Files: {n} · {size}",
        "sum_idle_est": "Files: {n} · {size} → ≈ {est}",
        "sum_run": "Done {done}/{total} · −{size}",
        "sum_done": "Done {ok}/{total} · saved {size}",
        "toast_done": "Done · {ok}/{total} · −{size}",
        "total_saved": "saved in total",
        "files_done": "files compressed",
        "operations": "operations",
        "today": "Today",
        "yesterday": "Yesterday",
        "skipped_n": "skipped {n}",
        # --- v3.7: support and source code ---
        "support": "Support",
        "support_title": "Support the work",
        "support_text": "Nexus Optimizer is free and stays free: "
                        "no subscription, no paid tier, no ads.\n\n"
                        "If it saved you an hour, a coffee is a fair trade.",
        "support_open": "Open the support page",
        "source_code": "Source code",
        "source_hint": "Free software, licensed under the AGPL-3.0",
        "close": "Close",
        "fallback_single": "→ single thread",
    },
}


for _code, _labels in LABELS.items():
    TRANSLATIONS[_code].update(_labels)


def t(key: str) -> str:
    return TRANSLATIONS.get(LANG, TRANSLATIONS["ru"]).get(key, key)


def tr_msg(msg: str) -> str:
    """Сообщения из воркеров приходят кодами (err_*) — переводим при показе."""
    if not msg:
        return msg
    d = TRANSLATIONS.get(LANG, TRANSLATIONS["ru"])
    return d.get(msg, msg)


def _localize_mode(mode: str) -> str:
    """История могла сохраняться на русском — показываем на текущем языке."""
    if not mode:
        return "—"
    key = str(mode).strip().lower()
    mapping = {
        "pdf": "PDF",
        "pdf merge": "PDF merge" if LANG == "en" else "PDF объединение",
        "фото": "Photos" if LANG == "en" else "Фото",
        "photo": "Photos" if LANG == "en" else "Фото",
        "видео": "Video" if LANG == "en" else "Видео",
        "video": "Video" if LANG == "en" else "Видео",
        "скан": "Scan" if LANG == "en" else "Скан",
        "скан→pdf": "Scan→PDF" if LANG == "en" else "Скан→PDF",
        "scan→pdf": "Scan→PDF" if LANG == "en" else "Скан→PDF",
        "скан→файлы": "Scan→files" if LANG == "en" else "Скан→файлы",
        "scan→files": "Scan→files" if LANG == "en" else "Скан→файлы",
    }
    if key in mapping:
        return mapping[key]
    for k, v in mapping.items():
        if k in key:
            return v
    return mode


def set_lang(code: str):
    global LANG
    LANG = "en" if code == "en" else "ru"


# Профили фото: (ключ перевода, max_side, quality)
IMG_PRESETS = [
    ("imgp_max", 800, 55),
    ("imgp_msg", 1280, 65),
    ("imgp_bal", 1200, 75),
    ("imgp_good", 1600, 82),
    ("imgp_high", 2048, 88),
    ("imgp_keep", 0, 80),
]

# Профили видео: (ключ, кодек, CRF, preset, max_height, audio_kbps)
VID_PRESETS = [
    ("vidp_arch_max", "H.264", 32, "slow", 720, 64),
    ("vidp_strong", "H.264", 28, "medium", 720, 96),
    ("vidp_compact", "H.264", 26, "medium", 0, 96),
    ("vidp_work", "H.264", 24, "medium", 0, 128),
    ("vidp_quality", "H.264", 20, "slow", 0, 160),
    ("vidp_h265_arch", "H.265", 30, "medium", 720, 64),
    ("vidp_h265_eff", "H.265", 26, "medium", 0, 96),
    ("vidp_av1", "AV1", 34, "medium", 0, 64),
    ("vidp_vp9", "VP9", 34, "medium", 0, 96),
]


# -------------------- константы / пути --------------------

MAX_WORKERS = max(1, min(16, (os.cpu_count() or 4) - 1))
SETTINGS_FILE = APPDATA_DIR / "settings.json"
HISTORY_FILE = APPDATA_DIR / "history.json"

# Отдельная временная папка на каждый запуск: несколько копий программы
# не затирают файлы друг друга.
TEMP_BASE = Path(tempfile.gettempdir()) / "NexusOptimizer"
TEMP_DIR = Path(os.environ["NEXUS_WORKER_TEMP"]) if _PDF_WORKER_MODE else TEMP_BASE / f"run_{os.getpid()}_{uuid.uuid4().hex[:8]}"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif",
              ".jfif", ".jp2"}
if HAS_HEIF:
    IMAGE_EXTS |= {".heic", ".heif", ".avif"}

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv",
              ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".3gp"}

CNW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _startupinfo():
    if sys.platform != "win32":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si


stop_flag = threading.Event()
app_closing = threading.Event()
history_lock = threading.Lock()
_active_procs = []
_active_procs_lock = threading.Lock()


def _register_proc(proc):
    with _active_procs_lock:
        if app_closing.is_set():
            proc.terminate()
        else:
            _active_procs.append(proc)


def _unregister_proc(proc):
    with _active_procs_lock:
        try:
            _active_procs.remove(proc)
        except ValueError:
            pass


def _terminate_proc(proc):
    try:
        if proc.poll() is None:
            proc.terminate()
    except Exception:
        pass
    time.sleep(0.25)
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def kill_active_processes():
    """Принудительно остановить FFmpeg и др. дочерние процессы."""
    with _active_procs_lock:
        procs = list(_active_procs)
    if not procs:
        return

    def terminate():
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass
        deadline = time.monotonic() + 0.4
        for proc in procs:
            try:
                proc.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
            finally:
                _unregister_proc(proc)

    # Only the captured handles belong to the old operation. A later batch
    # can register more children while these are exiting.
    thread = threading.Thread(target=terminate, name="nexus-stop", daemon=True)
    thread.start()
    return thread

# -------------------- FFmpeg --------------------

@functools.lru_cache(maxsize=1)
def find_ffmpeg() -> str | None:
    """
    Поиск ffmpeg для dev и PyInstaller onefile/onedir.
    Стратегия: imageio-ffmpeg (вшитый бинарник) → _MEIPASS → рядом с exe → PATH.
    """
    candidates: list = []

    # 1. imageio-ffmpeg (предпочтительно в сборке)
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            return p
    except Exception as e:
        _log_exc("imageio_ffmpeg", e)

    # 2. PyInstaller unpack dir
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates += [
            Path(meipass) / "ffmpeg.exe",
            Path(meipass) / "ffmpeg",
            Path(meipass) / "imageio_ffmpeg" / "binaries",
        ]

    # 2b. Nuitka binary dir
    nd = getattr(sys, "__nuitka_binary_dir", None)
    if nd:
        candidates += [
            Path(nd) / "ffmpeg.exe",
            Path(nd) / "ffmpeg",
            Path(nd) / "imageio_ffmpeg" / "binaries",
        ]

    # 3. Рядом с исполняемым файлом
    try:
        exe_dir = Path(sys.executable).resolve().parent
        candidates += [
            exe_dir / "ffmpeg.exe",
            exe_dir / "ffmpeg",
            exe_dir / "bin" / "ffmpeg.exe",
            exe_dir / "imageio_ffmpeg" / "binaries",
        ]
    except Exception as e:
        _log_exc("exe_dir", e)

    # 4. Известные пути Windows
    candidates += [
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        Path.home() / "ffmpeg" / "bin" / "ffmpeg.exe",
    ]

    for c in candidates:
        try:
            if c is None:
                continue
            if c.is_file() and c.name.lower().startswith("ffmpeg"):
                return str(c)
            if c.is_dir():
                for f in c.iterdir():
                    if f.is_file() and f.name.lower().startswith("ffmpeg"):
                        return str(f)
        except Exception as e:
            _log_exc(f"candidate {c}", e)

    # 5. PATH
    for name in ("ffmpeg", "ffmpeg.exe"):
        p = shutil.which(name)
        if p and os.path.isfile(p):
            return p
    return None


def _capture_command(command, timeout):
    if stop_flag.is_set():
        raise ProcessingCancelled()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, creationflags=CNW, startupinfo=_startupinfo())
    _register_proc(process)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if stop_flag.is_set():
                _terminate_proc(process)
                raise ProcessingCancelled()
            if time.monotonic() > deadline:
                _terminate_proc(process)
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                stdout, stderr = process.communicate(timeout=0.2)
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            _terminate_proc(process)
        _unregister_proc(process)
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()


@functools.lru_cache(maxsize=1)
def ffmpeg_encoders() -> frozenset:
    """Список кодировщиков в наличном ffmpeg (для автодетекта GPU)."""
    ff = find_ffmpeg()
    if not ff:
        return frozenset()
    try:
        r = _capture_command([ff, "-hide_banner", "-encoders"], timeout=20)
        txt = (r.stdout or b"").decode("utf-8", errors="ignore")
        names = set()
        for line in txt.splitlines():
            m = re.match(r"\s*[VAS][A-Z.]{5}\s+(\S+)", line)
            if m:
                names.add(m.group(1))
        return frozenset(names)
    except ProcessingCancelled:
        raise
    except Exception as e:
        _log_exc("ffmpeg encoders", e)
        return frozenset()


# Приоритет для офисных ПК: Intel QSV → NVENC → AMD AMF → Media Foundation
HW_PRIORITY = {
    "H.264": ["h264_qsv", "h264_nvenc", "h264_amf", "h264_mf"],
    "H.265": ["hevc_qsv", "hevc_nvenc", "hevc_amf", "hevc_mf"],
    "AV1": ["av1_qsv", "av1_nvenc", "av1_amf"],
}


_HW_PROBE_LOCK = threading.Lock()
_HW_PROBE_TTL = 7 * 86400  # раз в неделю перепроверяем железо


def _ffmpeg_fingerprint(ff: str) -> str:
    """Стабильный отпечаток бинарника: в onefile путь меняется каждый
    запуск (_MEIxxxx), поэтому — имя + размер."""
    try:
        return f"{os.path.basename(ff)}:{os.path.getsize(ff)}"
    except Exception:
        return os.path.basename(str(ff))


@functools.lru_cache(maxsize=None)
def probe_hw_encoder(enc: str) -> bool:
    """
    Реальная проверка кодировщика: -encoders показывает вкомпилированные
    кодеки, а не наличие железа (qsv числится и без Intel). Кодируем
    3 кадра в null — если железа/драйвера нет, инициализация падает.
    Результат кэшируется на процесс и в настройках (TTL 7 дней) — первое
    видео сессии не ждёт повторных проб.
    """
    ff = find_ffmpeg()
    if not ff:
        return False
    fp = _ffmpeg_fingerprint(ff)
    with _HW_PROBE_LOCK:
        cache = load_settings().get("hw_probe") or {}
        if (cache.get("fp") == fp
                and time.time() - cache.get("ts", 0) < _HW_PROBE_TTL
                and enc in (cache.get("res") or {})):
            ok = bool(cache["res"][enc])
            log.info("hw probe %s: %s (cache)", enc, "OK" if ok else "unavailable")
            return ok
    try:
        r = _capture_command(
            [ff, "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "color=black:s=128x128:d=0.2:r=15",
             "-frames:v", "3", "-pix_fmt", "nv12", "-c:v", enc,
             "-f", "null", "-"],
            timeout=25)
        ok = r.returncode == 0
        log.info("hw probe %s: %s", enc, "OK" if ok else "unavailable")
    except ProcessingCancelled:
        raise
    except Exception as e:
        _log_exc(f"hw probe {enc}", e)
        return False
    with _HW_PROBE_LOCK, SETTINGS_LOCK:   # reload, change and save as one step
        s = load_settings()
        cache = s.get("hw_probe") or {}
        if cache.get("fp") != fp:
            cache = {"fp": fp, "res": {}}
        cache.setdefault("res", {})[enc] = ok
        cache["ts"] = time.time()
        s["hw_probe"] = cache
        save_settings(s)
    return ok


def working_hw_encoders(codec: str) -> List[str]:
    """Рабочие (проверенные пробой) аппаратные кодировщики для кодека."""
    encs = ffmpeg_encoders()
    return [e for e in HW_PRIORITY.get(codec, [])
            if e in encs and probe_hw_encoder(e)]


def hw_encoders_available() -> List[str]:
    """Для сообщения в UI: проверяем самый показательный ряд — H.264."""
    return working_hw_encoders("H.264")


def _resolve_video_out(out: str, codec: str, container: str) -> Tuple[str, str]:
    """Согласовать кодек и контейнер. Возвращает (путь_выхода, итоговый_кодек)."""
    codec = (codec or "H.264").upper().replace(" ", "")
    if codec in ("H264", "AVC"):
        codec = "H.264"
    if codec in ("H265", "HEVC"):
        codec = "H.265"
    cont = (container or "MP4").upper().lstrip(".")
    if cont not in ("MP4", "MKV", "WEBM", "AVI"):
        cont = "MP4"

    if cont == "AVI" and codec != "H.264":
        codec = "H.264"  # AVI живёт только с H.264 (см. подсказку в UI)
    if cont == "WEBM" and codec not in ("VP9", "AV1"):
        codec = "VP9"
    if cont == "MP4" and codec == "VP9":
        cont = "WEBM"

    ext = {"MP4": ".mp4", "MKV": ".mkv", "WEBM": ".webm", "AVI": ".avi"}[cont]
    out = os.path.splitext(out)[0] + ext
    return out, codec


def video_out_ext(codec: str, container: str) -> str:
    """Итоговое расширение с учётом согласования кодек/контейнер."""
    out, _ = _resolve_video_out("x.tmp", codec, container)
    return os.path.splitext(out)[1]


def _probe_duration(ff: str, inp: str) -> float:
    try:
        pi = _capture_command([ff, "-nostdin", "-i", inp], timeout=15)
        err = (pi.stderr or b"").decode("utf-8", errors="ignore")
        mm = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", err)
        if mm:
            return int(mm.group(1)) * 3600 + int(mm.group(2)) * 60 + float(mm.group(3))
    except ProcessingCancelled:
        raise
    except Exception as e:
        _log_exc("probe duration", e)
    return 0.0


def _video_codec_args(codec: str, enc: Optional[str], crf: int, preset: str,
                      cont: str) -> List[str]:
    """
    Аргументы видеокодека.
    enc=None → программный кодек; enc="libaom" → запасной AV1;
    иначе — имя аппаратного кодировщика (h264_qsv и т.п.).
    """
    a: List[str] = []
    if enc and enc != "libaom":
        if enc.endswith("_qsv"):
            # Intel Quick Sync: ICQ-режим через global_quality
            a += ["-c:v", enc, "-global_quality", str(crf), "-preset", preset,
                  "-pix_fmt", "nv12"]
        elif enc.endswith("_nvenc"):
            a += ["-c:v", enc, "-rc", "vbr", "-cq", str(crf), "-b:v", "0",
                  "-preset", "p5", "-pix_fmt", "yuv420p"]
        elif enc.endswith("_amf"):
            lvl = max(18, min(42, 52 - int(crf)))
            a += ["-c:v", enc, "-rc", "qvbr", "-qvbr_quality_level", str(lvl),
                  "-quality", "balanced", "-pix_fmt", "yuv420p"]
        elif enc.endswith("_mf"):
            q = max(25, min(95, 100 - 2 * int(crf)))
            a += ["-c:v", enc, "-rate_control", "quality", "-quality", str(q),
                  "-pix_fmt", "nv12"]
        else:
            a += ["-c:v", enc, "-pix_fmt", "yuv420p"]
        if codec == "H.265" and cont == ".mp4":
            a += ["-tag:v", "hvc1"]
        return a

    # Программные кодеки
    if enc == "libaom":
        a += ["-c:v", "libaom-av1", "-crf", str(crf), "-cpu-used", "6",
              "-pix_fmt", "yuv420p"]
    elif codec == "H.264":
        a += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset,
              "-pix_fmt", "yuv420p", "-profile:v", "high",
              "-x264-params", "ref=3:bframes=3:me=hex:subme=6:aq-mode=1"]
    elif codec == "H.265":
        a += ["-c:v", "libx265", "-crf", str(crf), "-preset", preset,
              "-pix_fmt", "yuv420p"]
        if cont == ".mp4":
            a += ["-tag:v", "hvc1"]
    elif codec == "VP9":
        a += ["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-row-mt", "1"]
    elif codec == "AV1":
        a += ["-c:v", "libsvtav1", "-crf", str(crf), "-preset", "6",
              "-pix_fmt", "yuv420p"]
    else:
        a += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset,
              "-pix_fmt", "yuv420p"]
    return a


def _run_ff(cmd: List[str], label: str, duration: float, progress_cb) -> Tuple[int, bytes]:
    """Read progress asynchronously: stop and the watchdog never block on readline."""
    if stop_flag.is_set():
        return -9, b"stopped"
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    errp = TEMP_DIR / f"fferr_{time.time_ns()}.log"
    proc = None
    reader = None
    messages = queue.Queue()
    try:
        with open(errp, "w+b") as errf:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf,
                                    stdin=subprocess.DEVNULL, startupinfo=_startupinfo(),
                                    creationflags=CNW)
            _register_proc(proc)

            def read():
                try:
                    for line in proc.stdout:
                        messages.put(line)
                finally:
                    messages.put(None)
            reader = threading.Thread(target=read, daemon=True, name="ffmpeg-progress")
            reader.start()
            last_activity = time.monotonic()
            while True:
                if stop_flag.is_set():
                    _terminate_proc(proc)
                    return -9, b"stopped"
                if time.monotonic() - last_activity > 300:
                    _terminate_proc(proc)
                    return -2, b"FFmpeg stopped reporting progress"
                try:
                    line = messages.get(timeout=0.2)
                except queue.Empty:
                    if proc.poll() is not None:
                        break
                    continue
                if line is None:
                    break
                last_activity = time.monotonic()
                if progress_cb and duration > 0:
                    try:
                        text = line.decode("utf-8", errors="ignore").strip()
                        if text.startswith("out_time="):
                            hh, mm, ss = text.split("=", 1)[1].split(":")
                            current = int(hh) * 3600 + int(mm) * 60 + float(ss)
                            fraction = max(0.0, min(0.99, current / duration))
                            progress_cb(fraction, f"{label}{int(fraction * 100)}%")
                    except (ValueError, TypeError):
                        pass
            code = proc.wait()
            errf.flush()
            errf.seek(max(0, errf.tell() - 4000))
            return code or 0, errf.read()
    except Exception as error:
        _log_exc("ff run", error)
        return -1, str(error).encode("utf-8", errors="ignore")
    finally:
        if proc is not None:
            if proc.poll() is None:
                _terminate_proc(proc)
            _unregister_proc(proc)
            if reader:
                reader.join(timeout=1)
            if proc.stdout:
                proc.stdout.close()
        errp.unlink(missing_ok=True)


def process_video(inp: str, out: str, codec: str, crf: int, preset: str,
                  max_height: int, audio_kbps: int, container: str = "MP4",
                  use_hw: bool = True, progress_cb=None, strip_metadata: bool = True, encoder_cb=None):
    return nexus_media.compress_video(sys.modules[__name__], inp, out, codec, crf,
                                      preset, max_height, audio_kbps, container,
                                      use_hw, progress_cb, strip_metadata, encoder_cb)


# -------------------- utils --------------------

def load_json(path: Path, default):
    # A save replacing the file at this very moment denies access on Windows
    # for a few milliseconds; falling back to the default then would let the
    # next save overwrite the user's settings with defaults.
    deadline = time.monotonic() + 1.0
    while True:
        try:
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            return default
        except PermissionError as e:
            if time.monotonic() > deadline:
                _log_exc(f"load_json {path.name}", e)
                return default
            time.sleep(0.05)
        except Exception as e:
            _log_exc(f"load_json {path.name}", e)
            return default


def save_json(path: Path, data):
    """Unique staged names prevent concurrent settings writes colliding."""
    try:
        with AtomicOutput(path, TEMP_DIR) as stage:
            with open(stage.path, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            stage.commit()
    except Exception as error:
        _log_exc("save_json", error)


# One reader-modifier-writer of settings.json at a time inside the program:
# the window, the scanner and the hardware-encoder probe all keep settings in
# the same file, and an unguarded load-modify-save of one could undo another's.
SETTINGS_LOCK = threading.RLock()


def load_settings() -> dict:
    with SETTINGS_LOCK:
        return _load_settings()


def update_settings(changes: dict) -> None:
    """Change a few keys without losing what another thread just saved."""
    with SETTINGS_LOCK:
        settings = _load_settings()
        settings.update(changes)
        save_settings(settings)


def _load_settings() -> dict:
    defaults = {
        "theme": "System", "lang": "ru", "last_dir": "", "window_geo": {},
        "sound": True, "last_section": "pdf",
        # PDF
        "pdf_preset_key": "smart",
        "pdf_dpi": 130, "pdf_quality": 55, "pdf_gray": False,
        "pdf_multi": True, "pdf_move": True,
        "pdf_outdir": "", "pdf_recurse": False, "pdf_workers": "auto",
        "pdf_rename": "{name}_nexus",
        # Фото
        "img_preset_key": "imgp_bal",
        "img_quality": 78, "img_max_side": 0, "img_format": "JPEG",
        "img_multi": True, "img_move": True, "img_smart": True,
        "img_rename": "{name}_nexus",
        "img_outdir": "", "img_recurse": False, "img_workers": "auto",
        # Видео
        "vid_profile_key": "vidp_work",
        "vid_codec": "H.264", "vid_container": "MP4",
        "vid_crf": 24, "vid_preset": "medium", "vid_height": 0,
        "vid_audio": 128, "vid_multi": True, "vid_move": True,
        "vid_rename": "{name}_nexus", "vid_hw": True,
        "vid_outdir": "", "vid_recurse": False,
        # Сканер
        "scan_compress": True, "scan_pdf_preset": "",
        "scan_comp_dpi": 130, "scan_comp_q": 68, "scan_gray": False,
        "scan_folder": "", "scan_open_folder": True,
        "rename_template": "{name}_nexus",
    }
    data = load_json(SETTINGS_FILE, {})
    if isinstance(data, dict):
        defaults.update(data)
        # Up to 3.11 the PDF template lived in "rename_template", which the
        # photo section overwrote with its own on every run.
        if "pdf_rename" not in data and isinstance(data.get("rename_template"), str):
            defaults["pdf_rename"] = data["rename_template"]
    try:
        defaults["pdf_dpi"] = safe_int(defaults.get("pdf_dpi"), 130, 50, 300)
        defaults["pdf_quality"] = safe_int(defaults.get("pdf_quality"), 55, 20, 95)
        defaults["img_quality"] = safe_int(defaults.get("img_quality"), 78, 20, 100)
        defaults["img_max_side"] = safe_int(defaults.get("img_max_side"), 0, 0, 20000)
        defaults["vid_crf"] = safe_int(defaults.get("vid_crf"), 24, 14, 40)
        defaults["vid_height"] = safe_int(defaults.get("vid_height"), 0, 0, 8700)
        defaults["vid_audio"] = safe_int(defaults.get("vid_audio"), 128, 0, 320)
        defaults["scan_comp_dpi"] = safe_int(defaults.get("scan_comp_dpi"), 130, 50, 300)
        defaults["scan_comp_q"] = safe_int(defaults.get("scan_comp_q"), 68, 20, 95)
        defaults["lang"] = "en" if defaults.get("lang") == "en" else "ru"
        if defaults.get("theme") not in ("Dark", "Light", "System"):
            defaults["theme"] = "System"
        for k in ("pdf_workers", "img_workers"):
            v = str(defaults.get(k, "auto"))
            defaults[k] = v if v == "auto" or v.isdigit() else "auto"
        for k in ("pdf_sort", "img_sort", "vid_sort"):
            if defaults.get(k) not in ("added", "name", "size"):
                defaults[k] = "added"
    except Exception as e:
        _log_exc("load_settings sanitize", e)
    return defaults


def save_settings(data: dict):
    with SETTINGS_LOCK:
        save_json(SETTINGS_FILE, data)


HISTORY_KEEP = 1000   # operations kept across sessions (a few hundred KB)


def add_history(entry: dict):
    with history_lock:
        hist = load_json(HISTORY_FILE, [])
        if not isinstance(hist, list):
            hist = []
        if "names" not in entry:
            entry["names"] = []
        hist.insert(0, entry)
        save_json(HISTORY_FILE, hist[:HISTORY_KEEP])


def cleanup_temp():
    """Remove our candidates on every volume, then our own temporary tree."""
    try:
        cleanup_stage_journal(TEMP_DIR)
        remove_owned_tree(TEMP_DIR)
    except OSError as error:
        _log_exc("cleanup temp", error)


def cleanup_stale_temp():
    """Clean abandoned runs immediately, preserving every living process."""
    if not TEMP_BASE.exists():
        return
    for item in TEMP_BASE.iterdir():
        if item == TEMP_DIR or item.is_symlink():
            continue
        match = re.fullmatch(r"run_(\d+)(?:_[a-f0-9]+)?", item.name)
        try:
            if match and not process_alive(int(match.group(1))):
                cleanup_stage_journal(item)
                recover_received_scans(item)
                remove_owned_tree(item)
            elif not match and item.stat().st_mtime < time.time() - 86400:
                if item.is_dir():
                    remove_owned_tree(item)
                else:
                    item.unlink(missing_ok=True)
        except OSError:
            continue


def recover_received_scans(run_dir):
    """Keep a received raster if the app crashed before preprocessing began."""
    for folder in Path(run_dir).glob("scanjob_*"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        for received in folder.glob("page_*"):
            if received.is_symlink() or received.suffix.lower() not in (".bmp", ".png", ".jpg", ".jpeg", ".tif", ".tiff"):
                continue
            original = ScanSessionStore.DIR / ("raw_recovered_" + uuid.uuid4().hex + received.suffix)
            copy_atomic(received, original, TEMP_DIR)
            ScanSessionStore.recover_page(str(original), "interrupted")
            received.unlink()


def cleanup_batch_temp():
    """Удалить рабочие файлы пакетной обработки, не трогая страницы сканера."""
    try:
        if not TEMP_DIR.exists():
            return
        for f in TEMP_DIR.iterdir():
            try:
                if not f.is_file():
                    continue
                n = f.name
                if n.startswith(("chunk_", "merged_", "fferr_", "doc_raw_", "p_")) or \
                        (n.startswith("tmp") and n.endswith(".pdf")):
                    f.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


nexus_workers.configure(
    [sys.executable] if is_frozen() else [sys.executable, os.path.abspath(__file__)],
    TEMP_DIR, stop_flag, _register_proc, _unregister_proc, CNW, _startupinfo())
atexit.register(cleanup_temp)


def disk_free_bytes(path: str) -> int:
    try:
        return shutil.disk_usage(os.path.dirname(os.path.abspath(path)) or path).free
    except Exception:
        return 10 ** 15


def ensure_disk_space(path: str, need_bytes: int) -> bool:
    """need_bytes — примерный запас (обычно 1.2 * размер исходника)."""
    free = disk_free_bytes(path)
    return free > need_bytes + 50 * 1024 * 1024


def safe_filename(name: str) -> str:
    """Убирает запрещённые символы Windows."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(" .")
    return name or "file"


def safe_int(val, default: int = 0, min_v: int = None, max_v: int = None) -> int:
    try:
        if isinstance(val, str):
            val = val.strip().replace(",", ".")
            if not val:
                n = default
            else:
                n = int(float(val))
        else:
            n = int(val)
    except Exception:
        n = default
    if min_v is not None:
        n = max(min_v, n)
    if max_v is not None:
        n = min(max_v, n)
    return n


def path_too_long(path: str) -> bool:
    try:
        return len(os.path.abspath(path)) > 240
    except Exception:
        return False


def filter_existing_files(paths: list) -> tuple:
    """Убрать несуществующие/пустые. Возвращает (ok_list, skipped_msgs)."""
    ok, skipped = [], []
    for p in paths:
        try:
            p = os.path.normpath(str(p))
            if not os.path.isfile(p):
                skipped.append(f"{os.path.basename(p)}: {t('err_not_found')}")
                continue
            if os.path.getsize(p) <= 0:
                skipped.append(f"{os.path.basename(p)}: {t('err_empty')}")
                continue
            if path_too_long(p):
                skipped.append(f"{os.path.basename(p)}: {t('err_too_long')}")
                continue
            ok.append(p)
        except PermissionError as e:
            skipped.append(f"{os.path.basename(p)}: {t('err_no_access')}")
            _log_exc("filter_existing", e)
        except Exception as e:
            skipped.append(f"{os.path.basename(p)}: {e}")
            _log_exc("filter_existing", e)
    return ok, skipped


def ensure_writable_dir(dirpath: str) -> tuple:
    """Проверка что в папку можно писать. (ok, error_msg)."""
    try:
        dirpath = os.path.normpath(dirpath)
        if not dirpath:
            return False, t("err_dir")
        Path(dirpath).mkdir(parents=True, exist_ok=True)
        test = Path(dirpath) / f".nexus_write_test_{os.getpid()}.tmp"
        test.write_text("ok", encoding="utf-8")
        test.unlink(missing_ok=True)
        return True, ""
    except PermissionError as e:
        _log_exc("ensure_writable", e)
        return False, t("err_no_write")
    except OSError as e:
        _log_exc("ensure_writable", e)
        return False, f"{t('err_dir')}: {e}"
    except Exception as e:
        _log_exc("ensure_writable", e)
        return False, str(e)[:120]


def unique_out_path(path: str) -> str:
    """Если файл существует — добавить _2, _3..."""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    for i in range(2, 1000):
        cand = f"{base}_{i}{ext}"
        if not os.path.exists(cand):
            return cand
    return f"{base}_{int(time.time())}{ext}"


def apply_rename(template: str, original_path: str) -> str:
    """Пустой шаблон = оставить исходное имя файла."""
    import ntpath
    name = os.path.splitext(ntpath.basename(original_path))[0]
    template = (template or "").strip()
    if not template:
        return safe_filename(name)
    now = datetime.now()
    result = (template
              .replace("{name}", name)
              .replace("{date}", now.strftime("%Y%m%d"))
              .replace("{time}", now.strftime("%H%M%S")))
    result = safe_filename(result)
    if not result:
        result = name
    return result


def _rename_patiently(src: str, dst: str, patience: float = 2.0) -> None:
    """os.rename that waits while another program holds the file.

    On Windows a file open in Explorer's thumbnailer or preview pane, an
    antivirus scan, a cloud sync client or our own thumbnail reader cannot be
    renamed (sharing violation, PermissionError); such readers let go within
    moments. A plain rename is used on purpose: original/ is on the same
    volume, and shutil.move's copy-and-delete fallback used to leave a copy in
    original/ while the locked original stayed where it was.
    """
    deadline = time.monotonic() + patience
    delay = 0.05
    while True:
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.4)


def output_key(path):
    return os.path.normcase(os.path.realpath(path))


def next_output(path, reserved=None, first=2):
    """Keep outputs, fallback names and archived inputs in one namespace."""
    stem, ext = os.path.splitext(path)
    candidate = path
    while os.path.lexists(candidate) or (reserved is not None and output_key(candidate) in reserved):
        candidate = f"{stem}_{first}{ext}"
        first += 1
    if reserved is not None:
        reserved.add(output_key(candidate))
    return candidate


def original_destination(path: str, move: bool, reserved=None) -> str:
    directory, name = os.path.split(path)
    if move:
        directory = os.path.join(directory, "original")
    elif name.startswith("_original_"):
        return path
    else:
        name = "_original_" + name
    return next_output(os.path.join(directory, name), reserved, first=1)


def archive_original(path: str, move: bool, patience: float = 2.0, reserved=None) -> str | None:
    """Return the actual retained path, including a collision suffix."""
    try:
        if not os.path.isfile(path):
            return None
        dest = original_destination(path, move, reserved)
        if dest != path:
            if move:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
            _rename_patiently(path, dest, patience)
        return dest
    except Exception as error:
        if reserved is not None and "dest" in locals() and dest != path:
            reserved.discard(output_key(dest))
        _log_exc("move_to_original" if move else "protect_original", error)
        return None


def protect_original(input_path: str, patience: float = 2.0) -> bool:
    return archive_original(input_path, False, patience) is not None


def move_to_original(path: str, patience: float = 2.0) -> bool:
    return archive_original(path, True, patience) is not None


def finalize_output(inp: str, out: str, move: bool, *, restore_name=False, reserved=None):
    """Publish a completed file. Do not start moving originals after Stop."""
    original = inp if stop_flag.is_set() else archive_original(inp, move, reserved=reserved)
    if restore_name:
        # With an empty template the encoder writes to a separate sibling.
        # Never strip marker-like text from a user's directory or filename.
        final = inp
        if os.path.lexists(final):
            stem, extension = os.path.splitext(final)
            final = next_output(stem + "_nexus" + extension, reserved)
        try:
            os.rename(out, final)
            out = final
        except OSError as error:
            _log_exc("publish completed result", error)
    return original, out


def merge_pdfs(paths: List[str], output_pdf: str, progress_cb=None):
    if not fitz:
        return False, "err_pymupdf", 0, len(paths)
    if any(paths_alias(path, output_pdf) for path in paths):
        return False, "err_same_file", 0, len(paths)
    added = skipped = 0
    doc = fitz.open()
    toc = []
    try:
        for index, path in enumerate(paths, 1):
            if stop_flag.is_set():
                raise ProcessingCancelled()
            offset = doc.page_count
            try:
                with fitz.open(path) as part:
                    doc.insert_pdf(part)
                    toc.extend([level, title, page + offset if page > 0 else page]
                               for level, title, page in part.get_toc())
                added += 1
            except Exception as error:
                if doc.page_count > offset:
                    doc.delete_pages(offset, doc.page_count - 1)
                skipped += 1
                _log_exc("merge PDF", error)
            if progress_cb:
                progress_cb(index, max(1, len(paths)))
        if not added:
            return False, "err_add_pdf", 0, skipped
        if toc:
            doc.set_toc(toc)
        with AtomicOutput(output_pdf, TEMP_DIR, stop_flag) as stage:
            doc.save(stage.path, garbage=4, deflate=True)
            if not _pdf_output_ok(stage.path, doc.page_count):
                return False, "err_bad_result", 0, len(paths)
            stage.commit()
        return True, "OK", added, skipped
    except ProcessingCancelled:
        return False, "stopped", 0, len(paths)
    except Exception as error:
        return False, str(error)[:120], 0, len(paths)
    finally:
        doc.close()


def get_executor(max_workers):
    # Threads coordinate media tasks; native PDF work always uses headless
    # processes, with one persistent process per participating worker.
    return nexus_workers.NexusExecutor(max_workers=max_workers)


def play_sound():
    if HAS_SOUND:
        try:
            winsound.MessageBeep(winsound.MB_OK)
        except Exception:
            pass


def effective_workers(setting: str, cap: int, total: int) -> int:
    """'auto' → MAX_WORKERS; число → само число. Ограничение cap и total."""
    base = MAX_WORKERS if str(setting) == "auto" else safe_int(setting, MAX_WORKERS, 1, 32)
    return max(1, min(base, cap, max(1, total)))


def collect_files(path, exts: set, recurse: bool) -> List[str]:
    """Файл или папка → список файлов с нужными расширениями."""
    res: List[str] = []
    try:
        path = os.path.normpath(str(path).strip().strip("{}").strip('"'))
        if os.path.isfile(path):
            if Path(path).suffix.lower() in exts:
                res.append(path)
        elif os.path.isdir(path):
            if recurse:
                for root, dirs, files in os.walk(path):
                    # не подбирать уже сохранённые оригиналы
                    dirs[:] = [d for d in dirs if d.lower() != "original"]
                    for n in files:
                        if n.startswith("_original_"):
                            continue
                        if Path(n).suffix.lower() in exts:
                            res.append(os.path.join(root, n))
            else:
                for n in os.listdir(path):
                    f = os.path.join(path, n)
                    if os.path.isfile(f) and not n.startswith("_original_") \
                            and Path(n).suffix.lower() in exts:
                        res.append(f)
    except Exception as e:
        _log_exc("collect_files", e)
    return res


def _brace_parse(data: str) -> List[str]:
    """Запасной разбор строк DnD вида {path one} {path two}."""
    paths, cur, ins = [], "", False
    for ch in data:
        if ch == "{":
            ins, cur = True, ""
        elif ch == "}":
            ins = False
            if cur:
                paths.append(cur)
        elif ins:
            cur += ch
    if not paths and data.strip():
        paths = data.split()
    return paths

# -------------------- SCANNER --------------------
# Scanning runs in a separate worker process: NexusScan64.exe or NexusScan32.exe
# (scanner/NexusScan, .NET Framework 4.6.2, which is part of Windows 10/11).
#  - Only a 32-bit process can load the 32-bit TWAIN drivers that most office
#    MFPs still install; a 64-bit program cannot see them at all.
#  - WIA runs on the worker's STA thread. The old in-process code called WIA
#    from a plain thread without COM initialised: "CoInitialize has not been
#    called", and the WIA device list was always empty.
#  - A driver that crashes or hangs takes the worker down, never the program
#    and the pages already scanned.
# The worker reports JSON lines; pages arrive as BMP files and are turned into
# final page files here (orientation, blank check, JPEG or 1-bit PNG).

SCAN_SESSION_DIR = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                    / "NexusOptimizer" / "ScanSession")
SCAN_HELPER_LOG = APPDATA_DIR / "scanner.log"
SCAN_DPIS = (150, 200, 300, 400, 600)
SCAN_SOURCES = ("flatbed", "feeder", "duplex")
SCAN_COLORS = ("color", "gray", "bw")
SCAN_PAPERS = ("a4", "letter", "legal", "auto")
SCAN_LIST_TIMEOUT = 30      # s: a driver that hangs while being listed
SCAN_STALL_TIMEOUT = 240    # s without any sign of life while scanning
SCAN_CANCEL_GRACE = 10      # s to stop politely before the worker is killed
SCAN_BLANK_INK = 0.0002     # share of dark pixels below which a page is blank


def scan_helper_dir() -> Optional[Path]:
    """The folder with NexusScan64.exe / NexusScan32.exe and their TWAIN
    managers: inside the build, or scanner/out next to the sources."""
    cands = []
    env = os.environ.get("NEXUS_SCAN_HELPERS")
    if env:
        cands.append(Path(env))
    if is_frozen():
        cands.append(Path(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))) / "scan")
        cands.append(Path(os.path.dirname(sys.executable)) / "scan")
    cands.append(Path(os.path.dirname(os.path.abspath(__file__))) / "scanner" / "out")
    for c in cands:
        if (c / "NexusScan64.exe").is_file():
            return c
    return None


class ScanDevice:
    """A scanner as one of the workers sees it."""

    def __init__(self, ev: dict):
        self.backend = str(ev.get("backend") or "twain")
        self.arch = int(ev.get("arch") or 64)
        self.name = str(ev.get("name") or "").strip() or "Scanner"
        self.manufacturer = str(ev.get("manufacturer") or "").strip()
        self.family = str(ev.get("family") or "").strip()
        # what the worker needs to find the device again
        self.device = str(ev.get("id") or ev.get("name") or "")
        self.key = f"{self.backend}{self.arch}:{self.device}"

    @property
    def kind(self) -> str:
        if self.backend == "wia":
            return "WIA"
        return "TWAIN" if self.arch == 64 else t("scan_kind_twain32")

    @property
    def label(self) -> str:
        return f"{self.name}  ·  {self.kind}"

    def __repr__(self):
        return f"ScanDevice({self.key!r})"


def _helper_exe(helpers: Path, arch: int) -> Path:
    return helpers / ("NexusScan64.exe" if arch == 64 else "NexusScan32.exe")


def _run_helper(args: list, timeout: float) -> List[dict]:
    """Runs a worker command to the end; a hung driver is killed by timeout."""
    events: List[dict] = []
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, creationflags=CNW,
                                startupinfo=_startupinfo(), cwd=os.path.dirname(args[0]))
    except OSError as e:
        return [{"event": "note", "code": "helpers_missing", "detail": str(e)}]
    _register_proc(proc)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        events.append({"event": "note", "code": "timeout",
                       "detail": f"{os.path.basename(args[0])} {args[1]}"})
    finally:
        _unregister_proc(proc)
    for line in (out or b"").splitlines():
        try:
            events.append(json.loads(line.decode("utf-8", "replace")))
        except ValueError:
            continue
    return events


def list_scanners() -> Tuple[List[ScanDevice], List[dict]]:
    """All scanners the workers can reach: WIA, 64-bit and 32-bit TWAIN.

    Both workers are asked at the same time. The duplicates Windows creates
    are dropped: WIA devices re-exposed to 32-bit TWAIN as "WIA-..." sources,
    and a TWAIN driver installed in both bitnesses (the 64-bit one is kept).
    """
    helpers = scan_helper_dir()
    if helpers is None:
        return [], [{"event": "note", "code": "helpers_missing"}]
    results: dict = {}

    def ask(arch, extra):
        exe = _helper_exe(helpers, arch)
        if not exe.is_file():
            results[arch] = [{"event": "note", "code": "helpers_missing",
                              "detail": str(exe)}]
            return
        results[arch] = _run_helper(
            [str(exe), "list", "--log", str(SCAN_HELPER_LOG)] + extra,
            SCAN_LIST_TIMEOUT)

    threads = [threading.Thread(target=ask, args=(64, []), daemon=True),
               threading.Thread(target=ask, args=(32, ["--skip-wia"]), daemon=True)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(SCAN_LIST_TIMEOUT + 5)
    devices, notes = merge_scanner_events(results)
    log.info("scanners: %s; notes: %s", [d.key for d in devices],
             [n.get("code") for n in notes])
    return devices, notes


def merge_scanner_events(results: dict) -> Tuple[List[ScanDevice], List[dict]]:
    """{arch: [worker events]} → (devices without duplicates, notes)."""
    devices: List[ScanDevice] = []
    notes: List[dict] = []
    for arch in (64, 32):
        for ev in results.get(arch, []):
            if ev.get("event") == "device":
                if ev.get("bridge"):
                    continue
                devices.append(ScanDevice(ev))
            elif ev.get("event") in ("note", "error"):
                notes.append(ev)
    twain64 = {d.name.lower() for d in devices if d.backend == "twain" and d.arch == 64}
    uniq, seen = [], set()
    for d in devices:
        if d.backend == "twain" and d.arch == 32 and d.name.lower() in twain64:
            continue
        if d.key in seen:
            continue
        seen.add(d.key)
        uniq.append(d)
    order = {"wia": 0, "twain": 1}
    uniq.sort(key=lambda d: (order.get(d.backend, 2), -d.arch, d.name.lower()))
    return uniq, notes


def wia_service_running() -> Optional[bool]:
    """State of the Windows Image Acquisition service (stisvc); None if unknown."""
    try:
        adv = ctypes.windll.advapi32
        scm = adv.OpenSCManagerW(None, None, 0x0001)  # SC_MANAGER_CONNECT
        if not scm:
            return None
        try:
            svc = adv.OpenServiceW(scm, "stisvc", 0x0004)  # SERVICE_QUERY_STATUS
            if not svc:
                return None
            try:
                status = (ctypes.c_uint32 * 7)()
                if not adv.QueryServiceStatus(svc, status):
                    return None
                return status[1] == 4  # SERVICE_RUNNING
            finally:
                adv.CloseServiceHandle(svc)
        finally:
            adv.CloseServiceHandle(scm)
    except Exception:
        return None


class ScanJob:
    """One scan in a worker process.

    on_event(dict) is called from a reader thread with every worker event. It
    always ends with exactly one "done" event: when the worker dies (a crashed
    driver), is stopped by the stall watchdog or is killed after a cancel, the
    job reports that itself, so the pages received until then are kept.
    """

    def __init__(self, device: ScanDevice, opts: dict, out_dir: str,
                 parent_hwnd: int, on_event):
        self.device = device
        self.opts = dict(opts)
        self.out_dir = out_dir
        self.parent_hwnd = int(parent_hwnd or 0)
        self.on_event = on_event
        self.proc = None
        self.pages = 0
        self._last = time.time()
        self._state = "starting"
        self._done = False
        self._cancel = False
        self._killed = None  # None | "cancel" | "stall"
        self._lock = threading.Lock()

    def args(self, helpers: Path) -> list:
        o = self.opts
        a = [str(_helper_exe(helpers, self.device.arch)), "scan",
             "--backend", self.device.backend, "--device", self.device.device,
             "--out", self.out_dir,
             "--dpi", str(int(o.get("dpi", 300))),
             "--color", o.get("color", "color"),
             "--source", o.get("source", "flatbed"),
             "--paper", o.get("paper", "a4"),
             "--parent", str(self.parent_hwnd),
             "--log", str(SCAN_HELPER_LOG)]
        if o.get("ui"):
            a.append("--ui")
        if o.get("transfer") == "memory":
            a += ["--transfer", "memory"]
        return a

    def start(self):
        helpers = scan_helper_dir()
        if helpers is None:
            raise FileNotFoundError("NexusScan64.exe")
        try:
            # The driver's window may come to the front: Windows allows that
            # only to processes the foreground program permits.
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except Exception:
            pass
        args = self.args(helpers)
        log.info("scan: %s", " ".join(args[1:]))
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, creationflags=CNW,
                                     startupinfo=_startupinfo(), cwd=str(helpers))
        _register_proc(self.proc)
        threading.Thread(target=self._read, daemon=True, name="scan-read").start()
        threading.Thread(target=self._watch, daemon=True, name="scan-watch").start()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def cancel(self):
        """Stop after the current page; kill the worker if it does not listen."""
        with self._lock:
            if self._cancel or not self.running:
                return
            self._cancel = True
        try:
            self.proc.stdin.write(b"cancel\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass
        timer = threading.Timer(SCAN_CANCEL_GRACE, self._kill, args=("cancel",))
        timer.daemon = True
        timer.start()

    def _kill(self, why: str):
        if self.running:
            self._killed = why
            log.warning("scan worker killed (%s)", why)
            try:
                self.proc.kill()
            except OSError:
                pass

    def _watch(self):
        while self.running:
            time.sleep(1.0)
            # With the driver's window open the user takes their time.
            if self._state == "waiting_ui":
                continue
            if time.time() - self._last > SCAN_STALL_TIMEOUT:
                self._kill("stall")
                return

    def _emit(self, ev: dict):
        try:
            self.on_event(ev)
        except Exception as e:
            _log_exc("scan event handler", e)

    def _read(self):
        proc = self.proc
        try:
            for raw in proc.stdout:
                try:
                    ev = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                self._last = time.time()
                kind = ev.get("event")
                if kind == "status":
                    self._state = ev.get("code") or self._state
                elif kind == "page":
                    self.pages += 1
                    self._state = "scanning"
                elif kind == "done":
                    self._done = True
                self._emit(ev)
        except Exception as e:
            _log_exc("scan read", e)
        rc = proc.wait()
        _unregister_proc(proc)
        try:
            proc.stdin.close()
        except Exception:
            pass
        if not self._done:
            if self._killed == "cancel":
                self._emit({"event": "done", "pages": self.pages, "cancelled": True})
            else:
                code = "timeout" if self._killed == "stall" else "driver_crashed"
                self._emit({"event": "error", "code": code,
                            "detail": f"worker exit code 0x{rc & 0xFFFFFFFF:08X}"})
                self._emit({"event": "done", "pages": self.pages, "cancelled": False})


# ---- page processing ----

def _otsu_threshold(hist: List[int]) -> int:
    """The grey level that best separates ink from paper (Otsu's method)."""
    total = sum(hist)
    if not total:
        return 128
    sum_all = sum(i * h for i, h in enumerate(hist))
    w_b = sum_b = 0
    best, first, last = -1.0, 128, 128
    for i in range(256):
        w_b += hist[i]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += i * hist[i]
        m_b = sum_b / w_b
        m_f = (sum_all - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best * (1 + 1e-9):
            best, first, last = between, i, i
        elif between >= best * (1 - 1e-9):
            last = i
    # With no grey levels between ink and paper every threshold in the gap
    # is equally good: take the middle of it, not the edge next to the ink,
    # or faint print would fall on the paper side.
    return (first + last) // 2


def to_black_and_white(im):
    """Paper-relative Otsu threshold: pale ink must not turn into white paper."""
    gray = im.convert("L")
    histogram = gray.histogram()
    threshold = _otsu_threshold(histogram)
    total = sum(histogram)
    cumulative, paper = 0, 255
    for value, count in enumerate(histogram):
        cumulative += count
        if cumulative * 2 >= total:
            paper = value
            break
    threshold = min(max(80, threshold), max(80, paper - 4))
    return gray.point(lambda value: 255 if value > threshold else 0, mode="1")


def is_blank_page(im) -> bool:
    """Conservative blank detection; a faint note is still page content.

    This only nominates a page for the recoverable list. It never authorises
    destruction of the scan. Avoid making bleed-through and pencil equivalent.
    """
    g = im.convert("L")
    w, h = g.size
    if w < 20 or h < 20:
        return False
    # Keep a small edge margin: notes near the edge used to disappear too.
    mx, my = max(1, int(w * 0.015)), max(1, int(h * 0.015))
    core = g.crop((mx, my, w - mx, h - my))
    hist = core.histogram()
    total = sum(hist)
    cumulative, paper = 0, 255
    for value, count in enumerate(hist):
        cumulative += count
        if cumulative * 2 >= total:
            paper = value
            break
    # An 18-level contrast preserves grey pencil and pale ink. Uniform paper
    # and weak show-through remain candidates rather than permanent deletions.
    if paper < 160:
        return False
    dark = sum(hist[:max(0, paper - 18)])
    return total > 0 and dark / total < SCAN_BLANK_INK


def detect_skew_angle(im) -> float:
    """The small rotation (degrees, counter-clockwise) that makes text lines
    horizontal; 0.0 when the page has no clear lines.

    The page is reduced to a black-and-white ink mask; for each candidate
    angle the mask is rotated and squeezed into one column of row averages.
    Straight text lines give the sharpest alternation of dark and light rows.
    """
    g = im.convert("L")
    w, h = g.size
    scale = 1100.0 / max(w, h)
    if scale < 1.0:
        g = g.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                     Image.Resampling.BOX)
    t_ = _otsu_threshold(g.histogram())
    ink = g.point(lambda v: 255 if v < t_ else 0)
    W, H = ink.size
    m = int(min(W, H) * 0.05)
    ink = ink.crop((m, m, W - m, H - m))

    def score(angle: float) -> float:
        r = ink.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0)
        prof = list(r.resize((1, r.size[1]), Image.Resampling.BOX).tobytes())  # mode L: one byte per row
        return float(sum((prof[i + 1] - prof[i]) ** 2 for i in range(len(prof) - 1)))

    base = score(0.0)
    best_a, best_s = 0.0, base
    for k in range(-10, 11):
        a = k * 0.5
        if a == 0.0:
            continue
        s = score(a)
        if s > best_s:
            best_a, best_s = a, s
    center = best_a
    for k in range(-5, 6):
        a = round(center + k * 0.1, 2)
        if a == center:
            continue
        s = score(a)
        if s > best_s:
            best_a, best_s = a, s
    if base <= 0 or best_s < base * 1.06:
        return 0.0
    return best_a


def deskew_image(im):
    """Straightens a slightly rotated page. Returns (image, angle)."""
    angle = detect_skew_angle(im)
    if abs(angle) < 0.2:
        return im, 0.0
    if im.mode == "1":
        g = im.convert("L").rotate(angle, resample=Image.Resampling.BICUBIC,
                                   expand=False, fillcolor=255)
        return g.point(lambda v: 255 if v > 127 else 0, mode="1"), angle
    if im.mode not in ("L", "RGB"):
        im = im.convert("RGB")
    fill = 255 if im.mode == "L" else (255, 255, 255)
    return im.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False,
                     fillcolor=fill), angle


def save_page_image(im, path_base: str, dpi: float) -> str:
    """Lossless session pages: exactly one lossy encoding, at final export."""
    path = path_base + ".png"
    if im.mode not in ("1", "L", "RGB", "RGBA"):
        im = im.convert("RGB")
    extra = {"dpi": (round(dpi), round(dpi))} if dpi and dpi > 0 else {}
    with AtomicOutput(path, TEMP_DIR, stop_flag) as stage:
        im.save(stage.path, "PNG", compress_level=2, **extra)
        with Image.open(stage.path) as check:
            check.load()
            if check.size != im.size:
                raise OSError("err_bad_result")
        stage.commit()
    return path


def finalize_scan_page(src: str, dst_dir: Path, want_color: str, deskew: bool,
                       skip_blank: bool, dpi_hint: float = 0) -> dict:
    """Move received pages into recoverable storage before processing.

    The worker's original disappears only after a complete copy exists. An
    error or suspected blank page leaves the received raster recoverable.
    """
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    raw = str(dst_dir / f"raw_{time.time_ns()}{Path(src).suffix or '.bmp'}")
    copy_atomic(src, raw, TEMP_DIR)
    os.unlink(src)
    try:
        with Image.open(raw) as im0:
            im0.load()
            info_dpi = im0.info.get("dpi")
            im = ImageOps.exif_transpose(im0)
        # ImageFile.__exit__ closes fp, but BMP can still hold a Windows mmap.
        im0.close()
        dpi = float(dpi_hint or 0)
        try:
            if info_dpi and float(info_dpi[0]) >= 50:
                dpi = float(info_dpi[0])
        except (TypeError, ValueError):
            pass
        # Detect blankness before thresholding: BW must not erase faint ink
        # and then decide that the received page was empty.
        blank = bool(skip_blank and is_blank_page(im))
        # A BMP backup can be large. Replace it only with a validated lossless
        # PNG carrying the same raster, never with another JPEG generation.
        if im.mode in ("1", "L", "RGB", "RGBA") and Path(raw).suffix.lower() != ".png":
            compact_raw = save_page_image(im, str(Path(raw).with_suffix("")), dpi)
            os.unlink(raw)
            raw = compact_raw
        changed = False
        if blank:
            return {"path": None, "blank": True, "angle": 0.0,
                    "raw": raw, "recovery_path": raw, "dpi": dpi}
        if im.mode in ("P", "PA", "RGBA", "LA", "CMYK", "I", "I;16", "F"):
            im = im.convert("RGB")
            changed = True
        if want_color == "gray" and im.mode != "L":
            im = im.convert("L")
            changed = True
        elif want_color == "bw" and im.mode != "1":
            im = to_black_and_white(im)
            changed = True
        angle = 0.0
        if deskew:
            im, angle = deskew_image(im)
        changed = changed or abs(angle) >= 0.2
        path = save_page_image(im, str(dst_dir / f"page_{time.time_ns()}"), dpi) if changed else raw
        return {"path": path, "blank": False, "angle": angle, "raw": raw}
    except Exception as error:
        _log_exc("scan page", error)
        return {"path": None, "blank": False, "angle": 0.0, "raw": raw,
                "recovery_path": raw, "error": str(error)[:120]}


def rotate_page_file(path: str, degrees: int, dst_dir: Path, cancellable: bool = True) -> str:
    """Record rotation, keeping the received image bytes unchanged."""
    if not ScanSessionStore.owns(path):
        dst_dir = Path(dst_dir)
        dst_dir.mkdir(parents=True, exist_ok=True)
        copied = str(dst_dir / f"page_{time.time_ns()}{Path(path).suffix}")
        copy_atomic(path, copied, TEMP_DIR, stop_flag if cancellable else None)
        path = copied
    ScanSessionStore.rotate(path, degrees)
    return path


class ScanSessionStore(ScanStore):
    BASE = SCAN_SESSION_DIR
    DIR = SCAN_SESSION_DIR
    FILE = SCAN_SESSION_DIR / "pages.json"
    JOURNAL = TEMP_DIR


# -------------------- PDF --------------------
#
# Сжатие PDF — собственный конвейер по изображениям (тот же подход, что в
# NexusPDF 0.24). Раньше изображения отдавались rewrite_images самого MuPDF,
# и на корпусе типичных офисных сканов он делал три вещи неправильно:
#  - уменьшал только ВДВОЕ, а не до цели: скан 300 dpi при цели 100 выходил
#    150 dpi, а при цели 165 не уменьшался вовсе — весь «выигрыш» давало
#    низкое качество JPEG, отсюда мыло без экономии;
#  - серые и CMYK-сканы портил: серый перепривязывался к чужому цветовому
#    пространству (двоящаяся каша), CMYK становился чёрным прямоугольником;
#  - 1-битные сканы (факсы, ч/б режим МФУ) уменьшал до 150 dpi — буквы
#    рассыпались.
# Теперь каждое изображение решается отдельно, и у каждого решения есть
# откат. Текстовый слой OCR, закладки, ссылки и формы не трогаются: меняются
# только потоки изображений.

PDF_IMG_WORTH = 0.85            # замена: новый поток хотя бы на 15 % меньше
PDF_FILE_WORTH = 0.985          # файл: хотя бы на 1,5 % меньше, иначе исходник
PDF_DOWN_TRIGGER = 1.30         # плотнее цели на треть — уменьшаем до цели
PDF_SCAN_COVER = 0.80           # картинка на 80 % листа — страница-скан
PDF_MIN_STREAM = 2048           # мелочь не окупает ни риска, ни времени
PDF_BILEVEL_DPI = 300           # 1-bit text scans: crisp at 300 dpi, still ~3x below JPEG
PDF_BILEVEL_MIN_DPI = 200       # below that 1-bit letters turn ragged: JPEG stays
PDF_PAGE_BUDGET_PER_Q = 1.45    # KB per A4 document scan per JPEG quality point (smart: ~100 KB)
try:
    from PIL import features as _pil_features
    HAS_G4 = bool(_pil_features.check_codec("libtiff"))
except Exception:
    HAS_G4 = False
PDF_INFLIGHT_BYTES = 320 << 20  # пиксели «в работе» одновременно (офисные ПК)


def _placement_size(info: dict) -> Tuple[float, float]:
    """Показанный размер изображения в пунктах — из матрицы размещения.
    bbox у повёрнутых картинок врёт: это описанный прямоугольник, и скан,
    вставленный «на боку», выглядел бы в полтора раза плотнее."""
    try:
        a, b, c, d = info["transform"][:4]
        return math.hypot(a, b), math.hypot(c, d)
    except Exception:
        bb = info.get("bbox") or (0, 0, 0, 0)
        return abs(bb[2] - bb[0]), abs(bb[3] - bb[1])


def analyze_pdf(path: str) -> dict:
    """Профиль документа для пресета «умный»: похож ли он на скан и какой у
    сканов фактический DPI. Скан узнаётся по картинке на весь лист, а не по
    отсутствию текста: у скана после OCR текста полно (невидимого)."""
    info = {"pages": 0, "images": 0, "text_len": 0, "is_scanned_like": False,
            "avg_image_dpi": 0.0, "scan_pages": 0, "encrypted": False, "error": ""}
    if not fitz:
        return info
    doc = None
    try:
        doc = fitz.open(path)
        if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
            try:
                ok = doc.authenticate("")
            except Exception:
                ok = False
            if not ok:
                info["encrypted"] = True
                info["error"] = "protected"
                return info
        info["pages"] = doc.page_count
        sample = min(info["pages"], 12)
        text_len = image_count = scan_pages = 0
        dpis: List[float] = []
        for i in range(sample):
            page = doc[i]
            try:
                text_len += len(page.get_text("text") or "")
            except Exception:
                pass
            try:
                prect = page.rect
                area = max(1.0, abs(prect))
                best = 0.0
                # get_image_info: размещения БЕЗ декодирования пикселей
                for im in page.get_image_info():
                    image_count += 1
                    bb = fitz.Rect(im.get("bbox") or (0, 0, 0, 0)) & prect
                    cover = 0.0 if bb.is_empty else abs(bb) / area
                    best = max(best, cover)
                    sw, sh = _placement_size(im)
                    w, h = im.get("width") or 0, im.get("height") or 0
                    if cover >= 0.5 and sw > 1 and sh > 1 and w and h:
                        dpis.append(min(w / (sw / 72.0), h / (sh / 72.0)))
                if best >= PDF_SCAN_COVER:
                    scan_pages += 1
            except Exception:
                pass
        info["images"] = image_count
        info["text_len"] = text_len
        info["scan_pages"] = scan_pages
        if dpis:
            dpis.sort()
            info["avg_image_dpi"] = dpis[len(dpis) // 2]  # медиана
        sampled = max(1, sample)
        by_cover = scan_pages > 0 and scan_pages * 2 >= sampled
        by_text = image_count >= max(1, sampled // 2) and text_len < 40 * sampled
        info["is_scanned_like"] = by_cover or by_text
    except Exception as e:
        _log_exc("analyze_pdf", e)
    finally:
        if doc:
            try:
                doc.close()
            except Exception:
                pass
    return info


def resolve_pdf_params(preset: str, dpi: int, quality: int, info: dict) -> Tuple[int, int, bool]:
    """Пресет → конкретные (dpi, quality, structure_only).

    Числа рассчитаны на честное уменьшение до цели: основной выигрыш даёт
    удаление лишних пикселей, поэтому качество JPEG держится человеческим.
    Прежние 34–56 были вынужденными: движок не уменьшал, и экономию выжимали
    из качества — документы выходили мыльными."""
    structure_only = False
    if preset == "smart":
        if info.get("is_scanned_like"):
            # Скан плотнее 160 dpi: 130 dpi на экране и в офисной печати не
            # отличить, а весит вдвое меньше. Скан около 150 dpi уже в цели —
            # уменьшать его не из чего, и это честно.
            dpi, quality = (130, 68) if info.get("avg_image_dpi", 0) > 160 else (150, 70)
        else:
            dpi, quality = 150, 76
    elif preset == "aggressive":
        dpi, quality = 96, 45
    elif preset == "max":
        dpi, quality = 85, 40
    elif preset == "balanced":
        dpi, quality = 120, 60
    elif preset == "quality":
        dpi, quality = 220, 85
    elif preset == "structure":
        structure_only = True
        dpi, quality = 130, 60
    elif preset == "images":
        dpi, quality = 100, 50
    else:  # custom
        dpi = max(50, min(300, safe_int(dpi, 130)))
        quality = max(20, min(95, safe_int(quality, 55)))
    return dpi, quality, structure_only


def _pdf_stream_len(doc, xref: int) -> int:
    """Длина сжатого потока изображения (по словарю, без чтения данных)."""
    try:
        kind, val = doc.xref_get_key(xref, "Length")
        if kind == "int":
            return int(val)
        if kind == "xref":
            return int(doc.xref_object(int(val.split()[0]), compressed=True).strip())
    except Exception:
        pass
    try:
        return len(doc.xref_stream_raw(xref) or b"")
    except Exception:
        return 0


def _pdf_obj_text(doc, value: str, depth: int = 2) -> str:
    """Текст значения и объектов, на которые оно ссылается: у ICCBased число
    компонентов лежит в словаре профиля, у Indexed база — отдельным объектом."""
    parts = [value or ""]
    if depth > 0:
        for num in re.findall(r"(\d+) \d+ R", value or ""):
            try:
                parts.append(_pdf_obj_text(
                    doc, doc.xref_object(int(num), compressed=True) or "", depth - 1))
            except Exception:
                pass
    return " ".join(parts)


def _pdf_mask_is_opaque(doc, value: str) -> bool:
    """Only an ordinary, entirely white 8-bit mask can be discarded safely.
    Read from the inspection document: stream reads can change MuPDF caches."""
    try:
        xref = int(value.split()[0])
        if doc.xref_get_key(xref, "BitsPerComponent") != ("int", "8"):
            return False
        if doc.xref_get_key(xref, "ColorSpace") != ("name", "/DeviceGray"):
            return False
        if any(doc.xref_get_key(xref, k)[0] != "null" for k in ("Decode", "Mask", "SMask")):
            return False
        width = int(doc.xref_get_key(xref, "Width")[1])
        height = int(doc.xref_get_key(xref, "Height")[1])
        if not 0 < width * height <= 40_000_000:
            return False
        pixels = doc.xref_stream(xref)
        return len(pixels) == width * height and pixels.count(255) == len(pixels)
    except Exception:
        return False


def _pdf_image_meta(doc, xref: int) -> Optional[dict]:
    """Ключи изображения без декодирования. None — изображение не трогать."""
    def key(name):
        try:
            return doc.xref_get_key(xref, name)
        except Exception:
            return ("null", "null")

    # Прозрачность (мягкая маска, цветовой ключ, трафарет) JPEG испортит.
    mask_kind, mask_value = key("SMask")
    opaque_mask = mask_kind == "xref" and _pdf_mask_is_opaque(doc, mask_value)
    if (mask_kind != "null" and not opaque_mask) or key("Mask")[0] != "null":
        return None
    if key("ImageMask")[1] == "true":
        return None
    filt = key("Filter")[1]
    # CCITT/JBIG2 плотнее любого JPEG, а JPX перекодировать — риск без выгоды.
    if any(f in filt for f in ("CCITT", "JBIG2", "JPX")):
        return None
    kind, bpc = key("BitsPerComponent")
    if kind == "int" and int(bpc) <= 1:
        return None  # 1-битные сканы: уменьшение рассыпает буквы
    cs_kind, cs_val = key("ColorSpace")
    cs_text = _pdf_obj_text(doc, cs_val)
    # Плашечные цвета и Lab: перевод в RGB меняет вид документа.
    if any(s in cs_text for s in ("/Separation", "/DeviceN", "/Lab", "/Pattern")):
        return None
    indexed = "/Indexed" in cs_text
    comps = 0
    if not indexed:
        if "/DeviceGray" in cs_text or "/CalGray" in cs_text:
            comps = 1
        elif "/DeviceRGB" in cs_text or "/CalRGB" in cs_text:
            comps = 3
        elif "/DeviceCMYK" in cs_text:
            comps = 4
        m = re.search(r"/N (\d)", cs_text)
        if "/ICCBased" in cs_text and m:
            comps = int(m.group(1))
    return {
        "jpeg": "DCT" in filt,
        "cs_val": cs_val if cs_kind in ("xref", "array", "name") else "",
        "icc": "/ICCBased" in cs_text and not indexed,
        "comps": comps,
        "length": _pdf_stream_len(doc, xref),
        "opaque_mask": opaque_mask,
    }


def _pdf_collect_plan(doc) -> dict:
    """Collect actual image references and their largest displayed dimensions.
    Pixel hashes used by PyMuPDF resolve objects correctly even when several
    images have the same dimensions and compressed length. This document is
    for inspection only; its native caches are never saved."""
    plan: dict = {}
    for pno in range(doc.page_count):
        if stop_flag.is_set():
            break
        for info in doc[pno].get_image_info(xrefs=True):
            xref = info.get("xref", 0)
            if xref <= 0:
                continue  # inline images have no replaceable object
            sw, sh = _placement_size(info)
            entry = plan.setdefault(xref, {"w": 0.0, "h": 0.0, "page": pno, "cover": 0.0})
            entry["w"] = max(entry["w"], sw)
            entry["h"] = max(entry["h"], sh)
            rect = doc[pno].rect
            entry["cover"] = max(entry["cover"], sw * sh / max(1.0, rect.width * rect.height))
    return plan


def _pdf_looks_graphic(img) -> bool:
    """Мало различных цветов — схема, график, скриншот. Такие картинки
    остаются без потерь: JPEG даёт ореолы вокруг линий и букв."""
    w, h = img.size
    step = max(1, max(w, h) // 256)
    small = img.resize((max(1, w // step), max(1, h // step)),
                       Image.Resampling.NEAREST)
    return small.getcolors(24 if small.mode == "L" else 256) is not None


def _pdf_min_reduce(gray, step: int):
    """Darkest pixel of every step x step block (thin pale lines survive,
    unlike an averaging reduction). Shifted copies instead of MinFilter:
    seven times faster on a 300 dpi page."""
    w, h = max(1, gray.size[0] // step), max(1, gray.size[1] // step)
    gray = gray.crop((0, 0, w * step, h * step))
    first, last = -(step // 2), step - 1 - step // 2
    rows = gray
    for d in range(first, last + 1):
        if d:
            rows = ImageChops.darker(rows, ImageChops.offset(gray, -d, 0))
    block = rows
    for d in range(first, last + 1):
        if d:
            block = ImageChops.darker(block, ImageChops.offset(rows, 0, -d))
    return block.resize((w, h), Image.Resampling.NEAREST)


def _pdf_bilevel_threshold(img) -> Optional[int]:
    """Grey level to cut a scanned page into black and white at, or None when
    the page holds anything 1-bit would lose: colour (a blue signature, a
    stamp), grey areas (shading, photos), tinted or aged paper, or pale marks
    (pencil, a faint stamp) lighter than the ink."""
    small = img.copy()
    small.thumbnail((1000, 1000), Image.Resampling.BOX)
    count = small.size[0] * small.size[1]
    if small.mode == "RGB":
        r, g, b = small.split()
        spread = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                     ImageChops.darker(ImageChops.darker(r, g), b))
        if sum(spread.histogram()[48:]) > count * 0.0001:
            return None
        small = small.convert("L")
    hist = small.histogram()
    paper = max(range(128, 256), key=lambda v: hist[v])
    if paper < 215:
        return None
    threshold = _otsu_threshold(hist)
    if not 60 <= threshold < paper - 20:
        return None
    # flat mid-grey regions (shading, photos); glyph edges are never flat
    coarse = small.copy()
    coarse.thumbnail((600, 600), Image.Resampling.BOX)
    spread = ImageChops.subtract(
        coarse.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MaxFilter(3)),
        coarse.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MinFilter(3)))
    flat_mid = ImageChops.multiply(spread.point(lambda v: 255 if v < 24 else 0),
                                   coarse.point(lambda v: 255 if 40 < v < paper - 40 else 0))
    if flat_mid.histogram()[255] > coarse.size[0] * coarse.size[1] * 0.002:
        return None
    # pale strokes that do not touch ink would vanish
    gray = img.convert("L") if img.mode != "L" else img
    step = max(1, round(max(gray.size) / 1000))
    dark = _pdf_min_reduce(gray, step) if step > 1 else gray
    # one reduced pixel around the ink covers the anti-aliased glyph edges
    ink = dark.point(lambda v: 255 if v <= threshold else 0).filter(ImageFilter.MaxFilter(3))
    pale = dark.point(lambda v: 255 if threshold < v < paper - 25 else 0)
    if ImageChops.subtract(pale, ink).histogram()[255] > dark.size[0] * dark.size[1] * 0.0003:
        return None
    return threshold


def _pdf_page_budget(quality: int, place: dict) -> int:
    """Bytes a whole-page document scan may take: about 100 KB for an A4 page
    in the smart profile, less in the stronger ones, scaled by printed size."""
    area = max(0.25, min(4.0, place["w"] * place["h"] / (595.0 * 842.0)))
    return int(max(45.0, min(130.0, PDF_PAGE_BUDGET_PER_Q * quality)) * 1024 * area)


def _pdf_mask_sizes(size, dpi: float) -> list:
    """Sizes of a 1-bit page at 300, 240 and 200 dpi (never above the scan)."""
    out = []
    for target in nexus_mrc.MASK_DPIS:
        if target > dpi * 1.02 or target < PDF_BILEVEL_MIN_DPI:
            continue
        f = 1.0 if target >= dpi * 0.98 else target / dpi
        out.append((max(16, round(size[0] * f)), max(16, round(size[1] * f))))
    return out or [tuple(size)]


def _pdf_encode_g4(img, size, dpi: float = 0, budget: int = 0):
    """CCITT Group 4 of a black-and-white text scan, or None. The highest of
    300/240/200 dpi whose stream fits `budget` (0: `size` as is). Returns
    (data, mode, (w, h)); the mode tells _pdf_apply_image the bit polarity
    Pillow's TIFF writer used."""
    if not HAS_G4:
        return None
    threshold = _pdf_bilevel_threshold(img)
    if threshold is None:
        return None
    gray = img.convert("L") if img.mode != "L" else img
    result = None
    for target in (_pdf_mask_sizes(size, dpi) if budget and dpi else [tuple(size)]):
        scaled = gray if gray.size == target else gray.resize(target, Image.Resampling.LANCZOS, reducing_gap=3.0)
        bw = scaled.point(lambda v: 255 if v > threshold else 0, "1")
        stream = nexus_mrc.g4_stream(bw)
        if stream is None:
            return None
        result = (stream[0], "1" if stream[1] else "1w", bw.size)
        if not budget or len(stream[0]) <= budget:
            break
    return result


def _pdf_encode_job(job: dict):
    """Уменьшение и JPEG — без MuPDF, поэтому можно в пуле потоков (Pillow
    отпускает GIL на ресэмплинге и кодировании). None — оставить как было."""
    mode = "L" if job["n"] == 1 else "RGB"
    img = Image.frombytes(mode, (job["w"], job["h"]), job.pop("samples"))
    if job["graphic_check"] and _pdf_looks_graphic(img):
        return None
    scan = None
    if job.get("bilevel"):
        # the page scan at the 1-bit resolution (300 dpi or the scan's own)
        size = tuple(job["bilevel"])
        scan = img if img.size == size else img.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)
    bilevel = _pdf_encode_g4(scan, scan.size, job.get("bw_dpi", 0), job.get("budget", 0)) if scan else None
    jpeg_img = img.convert("L") if job["gray"] and img.mode != "L" else img
    size = (job["new_w"], job["new_h"])
    if jpeg_img.size != size:
        jpeg_img = jpeg_img.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)
    buf = io.BytesIO()
    jpeg_img.save(buf, "JPEG", quality=job["quality"], optimize=True)
    data, mode, w, h = buf.getvalue(), jpeg_img.mode, jpeg_img.size[0], jpeg_img.size[1]
    del img, jpeg_img, buf  # keep only the scan needed by the layered encoder
    if bilevel and len(bilevel[0]) < len(data):
        data, mode, (w, h) = bilevel[0], bilevel[1], bilevel[2]
    elif scan is not None and job.get("layers"):
        # a document on white paper with colour or grey: crisp 1-bit text over
        # a light paper layer, when that shows the page at least as faithfully
        if job["gray"] and scan.mode != "L":
            scan = scan.convert("L")
        try:
            layers = nexus_mrc.encode(scan, job["bw_dpi"], job["budget"], job["bg_dpi"], job["bg_quality"],
                                      compare_jpeg=data,
                                      max_bytes=min(len(data), job["old_len"] * PDF_IMG_WORTH))
        except Exception as e:
            _log_exc("pdf layered scan", e)
            layers = None
        if layers and layers["bytes"] < len(data):
            data, mode, w, h = layers, "mrc", scan.size[0], scan.size[1]
    if (data["bytes"] if mode == "mrc" else len(data)) >= job["old_len"] * PDF_IMG_WORTH:
        return None  # выигрыш не стоит потери качества
    return data, mode, w, h


def _pdf_prepare_image(doc, xref: int, place: dict, target_dpi: int,
                       quality: int, force_gray: bool, bilevel: bool = False) -> Optional[dict]:
    """Решение по одному изображению и декодирование (только MuPDF-поток)."""
    meta = _pdf_image_meta(doc, xref)
    if meta is None or meta["length"] <= PDF_MIN_STREAM:
        return None
    try:
        width = int(doc.xref_get_key(xref, "Width")[1])
        height = int(doc.xref_get_key(xref, "Height")[1])
    except Exception:
        return None
    if width < 16 or height < 16:
        return None
    sx = sy = 1.0
    bw_size = None
    scan_keys = {}
    if place["w"] > 1 and place["h"] > 1:
        dpi_x = width / (place["w"] / 72.0)
        dpi_y = height / (place["h"] / 72.0)
        # A whole-page scan dense enough for 1-bit text is decoded at up to
        # 300 dpi; _pdf_encode_job decides between 1-bit, layers and JPEG.
        # (CMYK stays JPEG: its colours after conversion are not trusted)
        if (bilevel and HAS_G4 and meta["comps"] in (1, 3)
                and place.get("cover", 0) >= PDF_SCAN_COVER
                and min(dpi_x, dpi_y) >= PDF_BILEVEL_MIN_DPI * 0.98):  # 200 dpi scans: rounding
            fx, fy = (f if f < 0.95 else 1.0 for f in (PDF_BILEVEL_DPI / dpi_x, PDF_BILEVEL_DPI / dpi_y))
            bw_size = (max(16, int(round(width * fx))), max(16, int(round(height * fy))))
            scan_keys = {
                "bw_dpi": min(dpi_x * fx, dpi_y * fy),
                "budget": _pdf_page_budget(quality, place),
                # layers need square pixels (a fax at 204 x 98 dpi stays 1-bit or JPEG);
                # an image under optional content (/OC: hidden, print-only) stays an image
                "layers": (abs(dpi_x - dpi_y) <= 0.03 * max(dpi_x, dpi_y)
                           and doc.xref_get_key(xref, "OC")[0] == "null"),
                "bg_dpi": max(60.0, min(100.0, target_dpi * 0.77)),
                "bg_quality": max(35, min(55, quality - 18)),
            }
        if max(dpi_x, dpi_y) > target_dpi * PDF_DOWN_TRIGGER:
            # каждая ось — к цели отдельно: растянутый скан (факс 204×98)
            # не теряет плотность по менее плотной оси
            sx = min(1.0, target_dpi / dpi_x)
            sy = min(1.0, target_dpi / dpi_y)
    shrink = sx < 0.999 or sy < 0.999
    gray = force_gray and meta["comps"] != 1
    # Quality applies even at the target DPI. The encoded-size gate below
    # retains already compact JPEGs without another generation of losses.
    pix = fitz.Pixmap(doc, xref)  # MuPDF сам применит Decode, Indexed, ICC
    if pix.alpha:
        pix = fitz.Pixmap(pix, 0)
    converted = False
    if pix.n >= 4:
        # CMYK → RGB: четырёхкомпонентный JPEG читают не все программы
        pix = fitz.Pixmap(fitz.csRGB, pix)
        converted = True
    if pix.n not in (1, 3):
        return None
    if pix.n == 1:
        gray = False
    new_w = max(16, int(round(width * sx)))
    new_h = max(16, int(round(height * sy)))
    # Грубое уменьшение кратно двум — средствами MuPDF (меньше памяти),
    # последние «меньше двух раз» — Lanczos, чтобы буквы остались чёткими.
    keep_w, keep_h = bw_size or (new_w, new_h)
    ratio = min(keep_w / pix.width, keep_h / pix.height)
    k = 0
    while k < 4 and ratio * (2 ** (k + 1)) <= 0.5:
        k += 1
    if k:
        pix.shrink(k)
    job = {
        "samples": pix.samples, "w": pix.width, "h": pix.height, "n": pix.n,
        "new_w": new_w, "new_h": new_h, "gray": gray, "quality": quality,
        "graphic_check": not meta["jpeg"], "old_len": meta["length"],
        "bilevel": bw_size,
        **scan_keys,
        # собственный ICC-профиль сохраняем, если каналы не менялись
        "keep_cs": meta["cs_val"] if meta["icc"] and not converted and not gray else "",
        "opaque_mask": meta["opaque_mask"],
    }
    del pix
    return job


def _pdf_apply_image(doc, xref: int, data: bytes, mode: str, w: int, h: int,
                     keep_cs: str, opaque_mask: bool = False):
    """Подмена потока на месте: все ссылки (страницы, формы) остаются."""
    if mode == "mrc":
        _pdf_apply_layers(doc, xref, data, keep_cs)
        return
    doc.update_stream(xref, data, compress=0)  # снимает Filter и DecodeParms
    if mode in ("1", "1w"):  # CCITT Group 4 from _pdf_encode_g4
        doc.xref_set_key(xref, "Filter", "/CCITTFaxDecode")
        doc.xref_set_key(xref, "Width", str(w))
        doc.xref_set_key(xref, "Height", str(h))
        doc.xref_set_key(xref, "BitsPerComponent", "1")
        doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
        doc.xref_set_key(xref, "Decode", "null")
        doc.xref_set_key(xref, "DecodeParms", f"<</K -1/Columns {w}/Rows {h}"
                         f"/BlackIs1 {'true' if mode == '1' else 'false'}>>")
        if opaque_mask:
            doc.xref_set_key(xref, "SMask", "null")
        return
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    doc.xref_set_key(xref, "Width", str(w))
    doc.xref_set_key(xref, "Height", str(h))
    doc.xref_set_key(xref, "BitsPerComponent", "8")
    doc.xref_set_key(xref, "ColorSpace", keep_cs or (
        "/DeviceGray" if mode == "L" else "/DeviceRGB"))
    # пиксели уже декодированы: старая инверсия/параметры фильтра неверны
    doc.xref_set_key(xref, "Decode", "null")
    doc.xref_set_key(xref, "DecodeParms", "null")
    if opaque_mask:
        doc.xref_set_key(xref, "SMask", "null")


def _pdf_apply_layers(doc, xref: int, layers: dict, keep_cs: str = ""):
    """The scan image object becomes a form of the same size that paints the
    paper layer, the coloured ink through its mask and the black text through
    its own. It stays the same object, so every page and form that shows it
    keeps working. The scan's own ICC colour space (keep_cs) carries over to
    the paper and ink layers, whose pixels are in that space."""
    def image(data, size, mode, extra=""):
        new = doc.get_new_xref()
        doc.update_object(new, f"<</Type/XObject/Subtype/Image/Width {size[0]}/Height {size[1]}"
                               f"/BitsPerComponent 8/ColorSpace/{'DeviceGray' if mode == 'L' else 'DeviceRGB'}"
                               f"/Interpolate true{extra}>>")
        doc.update_stream(new, data, compress=0)
        doc.xref_set_key(new, "Filter", "/DCTDecode")
        if keep_cs:
            doc.xref_set_key(new, "ColorSpace", keep_cs)
        return new

    def mask(part):
        w, h = part["size"]
        new = doc.get_new_xref()
        doc.update_object(new, f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}"
                               f"/ImageMask true/BitsPerComponent 1>>")
        doc.update_stream(new, part["data"], compress=0)
        doc.xref_set_key(new, "Filter", "/CCITTFaxDecode")
        doc.xref_set_key(new, "DecodeParms", f"<</K -1/Columns {w}/Rows {h}"
                                             f"/BlackIs1 {'true' if part['black_is_1'] else 'false'}>>")
        return new

    names = {"P": image(layers["bg"], layers["bg_size"], layers["bg_mode"])}
    content = ["/P Do"]
    if layers["tint"]:
        names["I"] = image(layers["fg"], layers["fg_size"], "RGB", f"/Mask {mask(layers['tint'])} 0 R")
        content.append("/I Do")
    names["T"] = mask(layers["text"])
    content.append(f"q {layers['ink_level'] / 255:.3f} g /T Do Q")
    resources = "".join(f"/{k} {v} 0 R" for k, v in names.items())
    doc.update_object(xref, f"<</Type/XObject/Subtype/Form/BBox[0 0 1 1]/Resources<</XObject<<{resources}>>>>>>")
    doc.update_stream(xref, " ".join(content).encode("ascii"), compress=0)


def _pdf_encode_memory(job: dict) -> int:
    """Estimated peak bytes for one job, including Pillow working buffers.

    At 300 dpi a colour A4 page has ~25 MiB of raw samples, but the layered
    encoder needs ~150 MiB with its split channels, masks and colour planes.
    Count the larger of the decode and encode stages, not just queued bytes.
    """
    size = (job["w"], job["h"])
    pixels = size[0] * size[1]
    bpp = 1 if job["n"] == 1 else 4  # Pillow stores RGB in four bytes
    image = pixels * bpp
    decode = len(job["samples"]) + image
    target = (job["new_w"], job["new_h"])
    resize = image + (target[0] * target[1] * bpp if size != target else 0)
    scan = job.get("bilevel")
    if not scan:
        return max(decode, resize)
    scan_pixels = scan[0] * scan[1]
    if tuple(scan) != size:
        resize += scan_pixels * bpp
    # The full-colour path needs ~18 bytes/pixel, including the RGB scan.
    # Greyscale and G4 avoid the split RGB bands and colour ink buffers.
    colour_layers = job.get("layers") and job["n"] == 3 and not job["gray"]
    encode = scan_pixels * (18 if colour_layers else 12)
    return max(decode, resize, encode)


def _pdf_recompress_images(doc, target_dpi: int, quality: int, force_gray: bool,
                           threads: int = 1, progress=None, inspection=None,
                           bilevel: bool = False) -> Tuple[int, int]:
    """Пер-картиночный конвейер. Возвращает (заменено, оставлено как было).
    MuPDF-вызовы — только в этом потоке; уменьшение и кодирование уходят в
    пул, а объём пикселей «в работе» ограничен памятью офисного ПК."""
    from collections import deque

    if inspection is None:
        # A separate instance also works for unsaved documents used by callers.
        with fitz.open(stream=doc.tobytes(), filetype="pdf") as reader:
            return _pdf_recompress_images(doc, target_dpi, quality, force_gray,
                                          threads, progress, reader, bilevel)
    plan = _pdf_collect_plan(inspection)
    inflight_limit = max(32 << 20, min(PDF_INFLIGHT_BYTES, int(available_memory() * 0.20)))
    items = sorted(plan.items(), key=lambda kv: kv[1]["page"])
    total = max(1, len(items))
    state = {"done": 0, "replaced": 0, "kept": 0, "inflight": 0}
    pool = ThreadPoolExecutor(max_workers=threads) if threads > 1 else None
    pending = deque()

    def finish(xref, result, size, keep_cs, opaque_mask=False):
        state["inflight"] -= size
        if result:
            # A failure here may leave the object's dictionary half changed.
            # Abort the entire staged output; never save a partial replacement.
            _pdf_apply_image(doc, xref, *result, keep_cs, opaque_mask)
            state["replaced"] += 1
        else:
            state["kept"] += 1
        state["done"] += 1
        if progress:
            progress(state["done"] / total)

    def drain_one():
        xref, fut, size, keep_cs, opaque_mask = pending.popleft()
        try:
            res = fut.result()
        except Exception as e:
            _log_exc(f"pdf image encode {xref}", e)
            res = None
        finish(xref, res, size, keep_cs, opaque_mask)

    try:
        for xref, place in items:
            if stop_flag.is_set():
                break
            try:
                estimate = int(inspection.xref_get_key(xref, "Width")[1]) * int(inspection.xref_get_key(xref, "Height")[1]) * 4
            except (ValueError, TypeError):
                estimate = 0
            # The native pixmap and the copied samples coexist during decode.
            while pending and state["inflight"] + 2 * estimate > inflight_limit:
                drain_one()
            if estimate > available_memory() * 0.50:
                finish(xref, None, 0, "")
                continue
            try:
                job = _pdf_prepare_image(inspection, xref, place, target_dpi, quality,
                                         force_gray, bilevel)
            except Exception as e:
                _log_exc(f"pdf image prepare {xref}", e)
                job = None
            if job is None:
                finish(xref, None, 0, "")
                continue
            keep_cs = job.pop("keep_cs")
            opaque_mask = job.pop("opaque_mask")
            size = _pdf_encode_memory(job)
            state["inflight"] += size
            if pool is None:
                try:
                    res = _pdf_encode_job(job)
                except Exception as e:
                    _log_exc(f"pdf image encode {xref}", e)
                    res = None
                finish(xref, res, size, keep_cs, opaque_mask)
                continue
            while pending and (len(pending) >= threads * 2 or
                               state["inflight"] > inflight_limit):
                drain_one()
            pending.append((xref, pool.submit(_pdf_encode_job, job), size, keep_cs, opaque_mask))
        while pending:
            drain_one()
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
    return state["replaced"], state["kept"]


def _pdf_subset_fonts(doc) -> None:
    """Keep only the glyphs a document uses in each embedded font: Word and
    LibreOffice exports often carry whole fonts (two thirds of the file in
    tests). Form fields and annotations may type or show glyphs that are not
    on the page, so such documents keep their fonts whole; so does any
    document MuPDF cannot subset."""
    try:
        if doc.is_form_pdf or any(page.first_annot for page in doc):
            return
        doc.subset_fonts()
    except Exception as error:
        _log_exc("subset fonts", error)


def _pdf_page_contrast(page, matrix) -> Tuple[int, int]:
    """Contrast over the full render and over fully covered pixels only.

    A 595 pt page at half scale ends at 297.5 pixels. MuPDF blends the
    partial column with white, making a solid black page look non-uniform.
    Keep the original whole-page check too, so real edge marks still count.
    """
    pix = page.get_pixmap(matrix=matrix, colorspace=fitz.csGRAY, alpha=False)
    if not pix.width or not pix.height:
        return 0, 0
    image = Image.frombuffer("L", (pix.width, pix.height), pix.samples, "raw", "L", pix.stride, 1)
    low, high = image.getextrema()
    full = high - low
    bounds = page.rect * matrix
    box = (max(0, math.ceil(bounds.x0) - pix.x), max(0, math.ceil(bounds.y0) - pix.y),
           min(pix.width, math.floor(bounds.x1) - pix.x), min(pix.height, math.floor(bounds.y1) - pix.y))
    if box == (0, 0, pix.width, pix.height) or box[2] <= box[0] or box[3] <= box[1]:
        return full, full
    low, high = image.crop(box).getextrema()
    return full, high - low


def _pdf_output_ok(path: str, pages_expected: int, source: str = None) -> bool:
    """Validate pages, live image streams and searchable content after saving.
    A page count alone accepts PDFs whose picture streams have disappeared."""
    try:
        with fitz.open(path) as result:
            if result.page_count != pages_expected:
                return False
            for page in result:
                for image in page.get_images(full=True):
                    if not result.xref_stream_raw(image[0]):
                        return False
            if source is not None:
                with fitz.open(source) as original:
                    if original.get_toc() != result.get_toc():
                        return False
                    for index in range(pages_expected):
                        before, after = original[index], result[index]
                        if before.get_text() != after.get_text():
                            return False
                        if len(before.get_links()) != len(after.get_links()):
                            return False
                        if before.read_contents() and not after.read_contents():
                            return False
                        # Rendering both files catches an otherwise valid blank
                        # or black page after a failed image rewrite.
                        zoom = min(0.5, 2048 / max(before.rect.width, before.rect.height,
                                                  after.rect.width, after.rect.height))
                        matrix = fitz.Matrix(zoom, zoom)
                        a = _pdf_page_contrast(before, matrix)
                        b = _pdf_page_contrast(after, matrix)
                        if any(old >= 16 and new < 4 for old, new in zip(a, b)):
                            return False
            return True
    except Exception as e:
        _log_exc("pdf validation", e)
        return False


def pdf_scan_summary(path: str) -> str:
    """What the pictures of a saved PDF really are, for the log: the text
    layer's resolution, the paper background's and that of ordinary pictures
    (the DPI setting covers only the last two)."""
    found = {"text": set(), "bg": set(), "pictures": set()}
    try:
        with fitz.open(path) as doc:
            for page in doc:
                images = {im[0]: im for im in page.get_images(full=True)}
                for info in page.get_image_info(xrefs=True):
                    im = images.get(info.get("xref", 0))
                    width_in = (info["bbox"][2] - info["bbox"][0]) / 72.0
                    if not im or width_in <= 0.5:
                        continue
                    dpi = round(info["width"] / width_in)
                    if doc.xref_get_key(im[0], "ImageMask")[1] == "true" or im[8] == "CCITTFaxDecode":
                        found["text"].add(dpi)
                    elif im[-1] and doc.xref_get_key(im[0], "Mask")[0] == "xref":
                        # ink colour of a layered page (a few dots per millimetre by
                        # design); its mask is text at full resolution
                        mask = int(doc.xref_get_key(im[0], "Mask")[1].split()[0])
                        if doc.xref_get_key(mask, "ImageMask")[1] == "true":
                            found["text"].add(round(int(doc.xref_get_key(mask, "Width")[1]) / width_in))
                    elif im[-1]:
                        found["bg"].add(dpi)
                    else:
                        found["pictures"].add(dpi)
    except Exception as e:
        _log_exc("pdf summary", e)
        return ""

    def span(values):
        low, high = min(values), max(values)
        return str(low) if high - low < 5 else f"{low}–{high}"
    return ", ".join(t("pdf_note_" + key).format(dpi=span(values)) for key, values in found.items() if values)


def _pdf_same_file(inp: str, out: str) -> bool:
    return paths_alias(inp, out)


def _process_pdf_once(inp: str, out: str, preset: str, dpi: int, quality: int, gray: bool,
                _resolved: dict = None, progress_cb=None, threads: int = 1):
    """
    Сжатие одного PDF. progress_cb(0..1) — прогресс по стадиям.
    _resolved — заранее рассчитанные параметры (без повторного анализа).
    threads — потоки на уменьшение и кодирование изображений внутри
    документа (для одиночного большого файла; в пакете — 1, там параллельны
    сами файлы).
    """
    def cb(frac):
        if progress_cb:
            try:
                progress_cb(frac)
            except Exception:
                pass

    if not fitz:
        return inp, False, "err_pymupdf", 0, 0
    orig = 0
    tmp = candidate = candidate_record = None
    try:
        if not os.path.isfile(inp):
            return inp, False, "err_not_found", 0, 0
        orig = os.path.getsize(inp)
        if _pdf_same_file(inp, out):
            return inp, False, "err_same_file", orig, orig
        if stop_flag.is_set():
            return inp, False, "stopped", orig, 0
        if not ensure_disk_space(out, int(orig * 1.2)):
            return inp, False, "err_no_space", orig, 0
        cb(0.04)

        if _resolved:
            rdpi = _resolved["dpi"]
            rq = _resolved["quality"]
            structure_only = _resolved["structure_only"]
            use_gray = _resolved.get("use_gray", _resolved.get("use_gray_raster", False))
        else:
            info = analyze_pdf(inp)
            if info.get("encrypted"):
                return inp, False, "err_protected", orig, 0
            rdpi, rq, structure_only = resolve_pdf_params(preset, dpi, quality, info)
            # Серый — для сканов: у вёрстки цвет не трогаем, только жмём
            # картинки чуть сильнее.
            use_gray = bool(gray) and bool(info.get("is_scanned_like")) \
                and not structure_only
            if gray and not use_gray and not structure_only:
                rq = max(28, rq - 8)

        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=str(TEMP_DIR))
        os.close(fd)
        cb(0.08)

        doc = fitz.open(inp)
        try:
            pages_before = doc.page_count
            if not structure_only:
                with fitz.open(inp) as inspection:
                    # 1-bit text scans in every lossy preset; "quality"
                    # (and custom quality 85+) keeps every grey level
                    _pdf_recompress_images(doc, rdpi, rq, use_gray,
                                           threads=max(1, int(threads or 1)),
                                           progress=lambda f: cb(0.08 + 0.72 * f),
                                           inspection=inspection,
                                           bilevel=preset != "quality" and rq < 85)
                if stop_flag.is_set():
                    return inp, False, "stopped", orig, 0
            cb(0.80)
            _pdf_subset_fonts(doc)
            kw = dict(garbage=4, deflate=True, deflate_images=True,
                      deflate_fonts=True, use_objstms=1)
            try:
                doc.save(tmp, clean=True, **kw)
            except Exception:
                doc.save(tmp, **kw)
            cb(0.88)
        finally:
            try:
                doc.close()
            except Exception:
                pass

        candidate, candidate_record = allocate_stage(out, TEMP_DIR)
        if pikepdf:
            try:
                with pikepdf.open(tmp) as pdf:
                    try:
                        if "/Metadata" in pdf.Root:
                            del pdf.Root.Metadata
                    except Exception:
                        pass
                    pdf.save(candidate, compress_streams=True,
                             object_stream_mode=pikepdf.ObjectStreamMode.generate,
                             recompress_flate=True)
            except Exception as e:
                _log_exc("pikepdf pass", e)
                shutil.copy2(tmp, candidate)
        else:
            shutil.copy2(tmp, candidate)
        cb(0.95)

        # Size first: validation renders every page twice, which is wasted
        # on a result that is going to be dropped anyway.
        new = os.path.getsize(candidate)
        if new >= orig * PDF_FILE_WORTH:
            try:
                os.unlink(candidate)
            except Exception:
                pass
            return inp, False, "err_no_gain", orig, orig

        if not _pdf_output_ok(candidate, pages_before, inp):
            try:
                os.unlink(candidate)
            except Exception:
                pass
            return inp, False, "err_bad_result", orig, 0
        if stop_flag.is_set():
            return inp, False, "stopped", orig, 0
        os.replace(candidate, out)
        candidate = None
        candidate_record.unlink(missing_ok=True)
        candidate_record = None
        cb(1.0)
        return inp, True, "OK", orig, new
    except PermissionError as e:
        _log_exc("process_pdf perm", e)
        return inp, False, "err_no_access", orig, 0
    except Exception as e:
        _log_exc("process_pdf", e)
        return inp, False, str(e)[:120], orig, 0
    finally:
        if candidate_record:
            candidate_record.unlink(missing_ok=True)
        for staged in (tmp, candidate):
            if staged and os.path.exists(staged):
                try:
                    os.unlink(staged)
                except Exception:
                    pass


def process_single_pdf_parallel(inp: str, out: str, preset: str, dpi: int,
                                quality: int, gray: bool, workers: int = 0,
                                progress_cb=None) -> Tuple[str, bool, str, int, int]:
    """
    Один (большой) PDF. Документ больше НЕ режется на куски: прежняя нарезка
    со склейкой теряла закладки, формы и общие ресурсы, а одинаковые картинки
    разных кусков решались по-разному. Параллелится тяжёлая часть —
    уменьшение и кодирование изображений — в пуле потоков внутри документа.
    progress_cb(done, total, text) — как у прежней версии.
    """
    workers = max(1, min(int(workers or MAX_WORKERS), 8))

    def cb(frac):
        if progress_cb:
            progress_cb(frac, 1.0, f"{int(frac * 100)}%")

    return process_pdf(inp, out, preset, dpi, quality, gray,
                       progress_cb=cb, threads=workers)


def process_pdf(inp: str, out: str, preset: str, dpi: int, quality: int, gray: bool,
                _resolved: dict = None, progress_cb=None, threads: int = 1,
                target_bytes: int = 0):
    return nexus_media.compress_pdf(sys.modules[__name__], inp, out, preset, dpi,
                                    quality, gray, _resolved, progress_cb, threads,
                                    target_bytes)


def pdf_preview(payload):
    return nexus_media.pdf_preview(sys.modules[__name__], payload)


# -------------------- Image --------------------

def is_photo_like_path(path: str) -> bool:
    """Фото или графика/скрин? Отдельное открытие + draft → быстро."""
    try:
        with Image.open(path) as im:
            im.draft("RGB", (96, 96))  # JPEG декодируется сразу уменьшенным
            small = im.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
        stat = ImageStat.Stat(small)
        if sum(stat.stddev) > 42:
            return True
        colors = small.getcolors(48 * 48)
        return (len(colors) if colors else 0) > 600
    except Exception:
        return True


_JPEG_EXTS = {".jpg", ".jpeg", ".jfif"}


def _same_format_family(inp: str, fmt: str) -> bool:
    ext = Path(inp).suffix.lower()
    fmt = fmt.upper()
    if fmt in ("JPEG", "JPG"):
        return ext in _JPEG_EXTS
    if fmt == "WEBP":
        return ext == ".webp"
    if fmt == "PNG":
        return ext == ".png"
    return False


def _has_oxipng() -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec("oxipng") is not None
    except Exception:
        return False


HAS_OXIPNG = _has_oxipng()


def png_worker_job(payload: dict) -> int:
    """Worker side of optimize_png: oxipng holds the GIL for the whole run
    (about a second for a full-page PNG), so it never runs in the window's
    process. Writes the output only when it is smaller."""
    import oxipng
    data = Path(payload["input"]).read_bytes()
    result = oxipng.optimize_from_memory(data, level=int(payload.get("level", 2)))
    if len(result) < len(data):
        Path(payload["output"]).write_bytes(result)
        return len(result)
    return len(data)


def optimize_png(data: bytes, level: int = 2) -> bytes:
    """Lossless PNG re-optimisation (oxipng: row filters, bit depth, palette;
    pixels, ICC profile and DPI stay identical) in a headless worker process.
    Any failure keeps Pillow's PNG."""
    if not HAS_OXIPNG or len(data) < 4096:
        return data
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    src, dst = TEMP_DIR / f"png_{token}_in.png", TEMP_DIR / f"png_{token}_out.png"
    try:
        src.write_bytes(data)
        nexus_workers.request_pdf({"op": "png", "input": str(src), "output": str(dst),
                                   "level": int(level)})
        if dst.is_file():
            better = dst.read_bytes()
            if 0 < len(better) < len(data):
                return better
    except ProcessingCancelled:
        raise
    except Exception as error:
        _log_exc("png optimise", error)
    finally:
        for path in (src, dst):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    return data


def process_image(inp: str, out: str, quality: int, max_side: int, fmt: str, smart: bool,
                  effort: str = "balanced", target_bytes: int = 0):
    return nexus_media.compress_image(sys.modules[__name__], inp, out, quality,
                                      max_side, fmt, smart, effort, target_bytes)


def images_to_pdf(paths: List[str], output_pdf: str, progress_cb=None) -> Tuple[bool, str, int, int]:
    return nexus_media.images_to_pdf(sys.modules[__name__], paths, output_pdf, progress_cb)

# -------------------- formatting --------------------

def human_size(nbytes: float) -> str:
    """18,2 МБ / 18.2 MB — по текущему языку."""
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ") if LANG == "ru" else \
            ("B", "KB", "MB", "GB", "TB")
    v = float(max(0, nbytes))
    i = 0
    while v >= 1024 and i < len(units) - 1:
        v /= 1024.0
        i += 1
    s = f"{v:.1f}" if i >= 2 else f"{v:.0f}"
    if LANG == "ru":
        s = s.replace(".", ",")
    return f"{s} {units[i]}"


# ---- иконки: рисуются кодом, две темы, кэш ----

_ICON_CACHE: dict = {}


def plain_scan_jpeg(src: str, out: str, stop=stop_flag) -> bool:
    """A scanned page as a JPEG file: an unrotated JPEG scan is copied byte
    for byte; anything else is encoded once at quality 92 with its DPI and
    transparency flattened onto white."""
    if paths_alias(src, out):
        return False
    try:
        image = ScanSessionStore.open_image(src)
        with Image.open(src) as original:
            copy_jpeg = original.format == "JPEG" and not ScanSessionStore.rotation(src)
        extra = {"dpi": image.info["dpi"]} if image.info.get("dpi") else {}
        if image.mode in ("RGBA", "LA", "P", "PA"):
            rgba = image.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        elif image.mode not in ("L", "RGB"):
            image = image.convert("RGB")
        with AtomicOutput(out, TEMP_DIR, stop) as stage:
            if copy_jpeg:
                shutil.copy2(src, stage.path)
            else:
                image.save(stage.path, "JPEG", quality=92, optimize=True, **extra)
            with Image.open(stage.path) as check:
                check.load()
                if ImageOps.exif_transpose(check).size != image.size:
                    return False
            stage.commit()
        return True
    except ProcessingCancelled:
        return False
    except Exception as error:
        _log_exc("export scan JPEG", error)
        return False


class _DetachedContext:
    """Модуль программы с собственным флагом остановки: короткий экспорт
    (перетаскивание страниц) не прерывается «Стопом» другой задачи и сам
    его не сбрасывает."""

    def __init__(self):
        self.stop_flag = threading.Event()

    def __getattr__(self, name):
        return getattr(sys.modules[__name__], name)


def main():
    ScanSessionStore.prepare()
    cleanup_stale_temp()
    from nexus_ui.app import run
    sys.exit(run(_CLI_PATHS))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if _PDF_WORKER_MODE:
        try:
            nexus_workers.serve(sys.modules[__name__], sys.argv[sys.argv.index("--nexus-pdf-worker") + 1])
        except (OSError, ValueError):
            pass
    else:
        main()





