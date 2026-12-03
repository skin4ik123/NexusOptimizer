"""Section logic shared by the window: the file list, the batch engine, task
bookkeeping and the message protocol between worker threads and the window.

Nothing here touches widgets. A window class mixes SectionCore in and
implements the ui_* hooks; worker threads only ever put messages on
msg_queue, and the window drains it on its own thread (handle_message).
"""
from __future__ import annotations

import os
import queue
import threading
import time
from concurrent.futures import as_completed
from datetime import datetime
from typing import Callable, List, Optional

import NexusPDFOptimizer as core

SECTION_EXTS = {"pdf": {".pdf"}}


def classify_paths(paths: List[str]) -> Optional[str]:
    """Section that should receive dropped/forwarded paths: the majority of
    PDF / picture / video files decides (folders are sampled, 200 entries)."""
    counts = {"pdf": 0, "img": 0, "vid": 0}

    def bump(ext):
        if ext == ".pdf":
            counts["pdf"] += 1
        elif ext in core.IMAGE_EXTS:
            counts["img"] += 1
        elif ext in core.VIDEO_EXTS:
            counts["vid"] += 1

    for path in paths:
        if os.path.isdir(path):
            try:
                for index, entry in enumerate(os.scandir(path)):
                    if index >= 200:
                        break
                    bump(os.path.splitext(entry.name)[1].lower())
            except OSError:
                pass
        else:
            bump(os.path.splitext(path)[1].lower())
    best = max(counts, key=counts.get)
    core.log.info("routed %d path(s) -> %s %s", len(paths), best, counts)
    return best if counts[best] > 0 else None


class TaskHost:
    """Window-wide bookkeeping of background threads (close waits for them)."""

    def __init__(self):
        self._tasks = set()
        self._task_lock = threading.Lock()
        self._sections = {}

    def busy_section(self):
        return next((section for section in self._sections.values()
                     if getattr(section, "is_running", False) or getattr(section, "_preview_busy", False)
                     or getattr(section, "_recovery_busy", False) or getattr(section, "_edit_busy", False)), None)

    def tasks_alive(self) -> bool:
        with self._task_lock:
            return any(thread.is_alive() for thread in self._tasks)


class SectionCore:
    """File list + batch engine of one section (PDF, photos, video, scanner)."""

    EXTS: set = set()
    EMPTY_KEY = "no_files"
    MODE = "?"
    THUMBS = False

    def init_core(self, app):
        self.app = app
        self.settings = core.load_settings()
        self.files: List[str] = []
        self.is_running = False
        self.msg_queue: queue.Queue = queue.Queue()
        self._futures = []
        self._selected: set = set()
        self._sizes: dict = {}
        self._states: dict = {}       # path -> new/queued/run/prog/done/warn/unchanged/limit/fail
        self._added_seq: dict = {}
        self._seq_counter = 0
        self._busy = False
        self._preview_busy = False
        self._recovery_busy = False
        self._edit_busy = False

    # ---- hooks the window implements --------------------------------------
    def ui_files_added(self, paths: List[str]): pass
    def ui_files_removed(self, paths: List[str]): pass
    def ui_order_changed(self): pass
    def ui_count_changed(self): pass
    def ui_row_state(self, path: str, state: str, data=None): pass
    def ui_row_retarget(self, old: str, new: str): pass
    def ui_progress(self, value: float, text: Optional[str] = None): pass
    def ui_busy(self, on: bool): pass
    def ui_status(self, text: str, kind: str = "muted"): pass
    def ui_log(self, text: str): pass
    def ui_toast(self, text: str, kind: str = "ok", action=None, timeout: int = 6000): pass
    def ui_badge(self, text: str): pass
    def ui_running(self, on: bool): pass
    def ui_summary(self, text: str): pass
    def ui_thumb(self, key, pil, size): pass
    def ui_section_message(self, item): pass

    # ---- options the window provides ----------------------------------------
    def opt_outdir(self) -> str: return ""
    def opt_move(self) -> bool: return True
    def opt_template(self) -> str: return "{name}_nexus"
    def opt_recurse(self) -> bool: return False
    def collect_settings(self) -> Optional[dict]: return None

    # ---- small helpers ---------------------------------------------------------
    def show_toast(self, text: str, kind: str = "ok", action=None, timeout: int = 6000):
        self.ui_toast(text, kind, action, timeout)

    def _log(self, message: str):
        core.log.info("[ui] %s", message)
        self.ui_log(message)

    def _outdir(self) -> str:
        folder = (self.opt_outdir() or "").strip()
        return os.path.normpath(folder) if folder else ""

    def summary_idle_text(self) -> str:
        count = len(self.files)
        total = sum(self._sizes.get(path, 0) for path in self.files)
        return core.t("sum_idle").format(n=count, size=core.human_size(total)) if count else ""

    # ---- tasks -------------------------------------------------------------------
    def _start_task(self, target, args=(), name="nexus-task"):
        if core.app_closing.is_set():
            return None

        def run():
            try:
                target(*args)
            except core.ProcessingCancelled:
                pass
            except Exception as error:
                core._log_exc(name, error)
                self.msg_queue.put(("error", str(error)[:160]))
            finally:
                with self.app._task_lock:
                    self.app._tasks.discard(threading.current_thread())
        thread = threading.Thread(target=run, daemon=True, name=name)
        with self.app._task_lock:
            self.app._tasks.add(thread)
        thread.start()
        return thread

    def _can_begin(self) -> bool:
        busy = self.app.busy_section()
        if core.app_closing.is_set():
            return False
        if self.is_running or self._preview_busy or self._recovery_busy or self._edit_busy or busy is not None:
            self.show_toast(core.t("other_task_running"), "warn")
            return False
        core.stop_flag.clear()
        return True

    def _stop(self):
        if not self.is_running and not self._preview_busy and not self._recovery_busy:
            return
        core.stop_flag.set()
        self._log("⏹ " + core.t("stopping"))
        self.ui_status(core.t("stopping"), "warn")
        try:
            core.kill_active_processes()
        except Exception:
            pass
        for future in self._futures:
            try:
                future.cancel()
            except Exception:
                pass

    # ---- file list -----------------------------------------------------------------
    def _collect_paths(self, path) -> List[str]:
        return core.collect_files(path, self.EXTS, self.opt_recurse())

    def add_paths(self, paths: List[str]) -> List[str]:
        known = set(self.files)
        fresh = []
        for path in paths:
            for found in self._collect_paths(path):
                found = os.path.normpath(found)
                if found not in known:
                    known.add(found)
                    self.files.append(found)
                    self._seq_counter += 1
                    self._added_seq[found] = self._seq_counter
                    try:
                        self._sizes[found] = os.path.getsize(found)
                    except OSError:
                        self._sizes[found] = 0
                    self._states[found] = "new"
                    fresh.append(found)
        if fresh:
            self.ui_files_added(fresh)
            self.apply_sort(self.sort_mode())
            self.ui_count_changed()
            self._log(f"+ {len(fresh)}")
        return fresh

    def sort_mode(self) -> str:
        return "added"

    def apply_sort(self, mode: str):
        before = list(self.files)
        if mode == "name":
            self.files.sort(key=lambda p: os.path.basename(p).lower())
        elif mode == "size":
            self.files.sort(key=lambda p: self._sizes.get(p, 0), reverse=True)
        else:
            self.files.sort(key=lambda p: self._added_seq.get(p, 0))
        if self.files != before:
            self.ui_order_changed()

    def remove_selected(self):
        targets = [p for p in self.files if p in self._selected]
        if not targets:
            return
        self._forget_many(targets)
        self.ui_files_removed(targets)
        self.ui_count_changed()

    def clear_files(self):
        gone = list(self.files)
        self._forget_many(gone)
        self._selected.clear()
        self.ui_files_removed(gone)
        self.ui_count_changed()

    def _forget_many(self, paths):
        """_forget for many paths in one pass (10 000 files: no quadratic list.remove)."""
        gone = set(paths)
        for path in gone:
            self._sizes.pop(path, None)
            self._added_seq.pop(path, None)
            self._states.pop(path, None)
            self._selected.discard(path)
        self.files[:] = [p for p in self.files if p not in gone]

    def _forget(self, path):
        self._sizes.pop(path, None)
        self._added_seq.pop(path, None)
        self._states.pop(path, None)
        self._selected.discard(path)
        if path in self.files:
            self.files.remove(path)

    def retarget(self, old: str, new: str):
        """The list entry follows its result after the original was moved."""
        new = os.path.normpath(new)
        if old == new or old not in self.files:
            return
        if new in self.files:
            self._forget(old)
            self.ui_files_removed([old])
            self.ui_count_changed()
            return
        self.files[self.files.index(old)] = new
        for table in (self._added_seq, self._states):
            if old in table:
                table[new] = table.pop(old)
        self._sizes.pop(old, None)
        try:
            self._sizes[new] = os.path.getsize(new)
        except OSError:
            self._sizes[new] = 0
        if old in self._selected:
            self._selected.discard(old)
            self._selected.add(new)
        self.ui_row_retarget(old, new)

    def set_state(self, path: str, state: str, data=None):
        current = self._states.get(path)
        if current is None:
            return
        if state == "queued" and current in ("done", "warn", "unchanged", "limit", "fail"):
            return
        self._states[path] = state
        self.ui_row_state(path, state, data)

    # ---- batch -----------------------------------------------------------------------
    def _preflight_files(self, snapshot: list) -> list:
        """Drop vanished files, check the destination folder and free space."""
        ok, skipped = core.filter_existing_files(snapshot)
        for message in skipped[:15]:
            self._log(f"⚠ {message}")
        if skipped and len(skipped) > 15:
            self._log(f"⚠ … +{len(skipped) - 15}")
        if not ok:
            self.show_toast(core.t("no_avail_files"), "warn")
            return []
        folder = self._outdir() or os.path.dirname(ok[0])
        writable, error = core.ensure_writable_dir(folder)
        if not writable:
            self.show_toast(error or "Cannot write", "err")
            return []
        probe = os.path.join(folder, "probe")
        average = sum(os.path.getsize(p) for p in ok[:20]) // max(1, min(20, len(ok)))
        if not core.ensure_disk_space(probe, average + 10 * 1024 * 1024):
            self.show_toast(core.t("disk_low"), "err")
            return []
        return ok

    def launch_batch(self, *, ext_fn, serial_fn, workers: int, mode: str, single_fn=None):
        """Prepare and start a background batch (call from the section's start)."""
        settings = self.collect_settings()
        if isinstance(settings, dict):
            core.save_settings(settings)
        self.settings = core.load_settings()
        core.stop_flag.clear()
        # Compressed rows point at their result: a second pass would compress
        # the result again and move it to original/.
        pending = [p for p in self.files if self._states.get(p) not in ("done", "warn")]
        if not pending:
            self.show_toast(core.t("all_processed"), "warn")
            return False
        snapshot = self._preflight_files(pending)
        if not snapshot:
            return False
        outdir = self._outdir()
        if outdir:
            self._log("ℹ " + core.t("outdir_note"))
        self.is_running = True
        self.ui_running(True)
        self.ui_progress(0.0)
        self._log(f"——— {mode} ———")
        move = bool(self.opt_move()) and not outdir
        template = (self.opt_template() or "").strip()
        self._start_task(self._batch_worker,
                         args=(snapshot, ext_fn, serial_fn, workers, mode, single_fn, outdir, move, template),
                         name="batch")
        return True

    @staticmethod
    def _real_out(out: str) -> str:
        """Actual result name (the container or format may change the extension)."""
        if os.path.isfile(out):
            return out
        base = os.path.splitext(out)[0]
        for ext in (".mp4", ".webm", ".mkv", ".avi", ".jpg", ".webp", ".png", ".pdf"):
            if os.path.isfile(base + ext):
                return base + ext
        return out

    def _batch_worker(self, snapshot, ext_fn, serial_fn, workers, mode, single_fn, outdir, move, template):
        q = self.msg_queue
        t = core.t
        total = len(snapshot)
        changed = unchanged = failed = warnings = saved = moved = processed = 0
        names = []
        busy_originals = []
        folder = outdir or os.path.dirname(snapshot[0])
        tasks, planned = [], set()
        for inp in snapshot:
            directory = outdir or os.path.dirname(inp)
            out = os.path.join(directory, core.apply_rename(template, inp) + ext_fn(inp))
            if not outdir and core.paths_alias(inp, out):
                stem, extension = os.path.splitext(out)
                out = stem + ".__nexus_tmp__" + extension
            out = core.unique_out_path(out)
            while os.path.normcase(out) in planned:
                stem, extension = os.path.splitext(out)
                out = core.unique_out_path(stem + "_2" + extension)
            planned.add(os.path.normcase(out))
            tasks.append((inp, out))
        q.put(("file_all", list(snapshot)))

        def handle(result, hint):
            nonlocal changed, unchanged, failed, warnings, saved, moved, processed
            inp, ok, message, orig, new = result
            processed += 1
            if ok:
                changed += 1
                names.append(os.path.basename(hint))
                saved += max(0, orig - new)
                warning = message == "OK_TARGET_MISSED"
                warnings += int(warning)
                q.put(("file", inp, "warn" if warning else "done", (orig, new)))
                q.put(("log", f"✓ {os.path.basename(inp)}  {core.human_size(orig)} → {core.human_size(new)}"))
                if warning:
                    q.put(("log", "⚠ " + t("target_missed")))
                result_path = hint
                if not outdir:
                    preserved, result_path = core.finalize_output(inp, hint, move)
                    moved += int(preserved)
                    if not preserved and os.path.isfile(inp):
                        busy_originals.append(inp)
                if os.path.isfile(result_path):
                    q.put(("file_result", inp, result_path))
            elif message == "err_no_gain":
                unchanged += 1
                q.put(("file", inp, "unchanged", None))
                q.put(("log", "○ " + os.path.basename(inp) + " — " + t("already_optimized")))
            elif message != "stopped":
                failed += 1
                q.put(("file", inp, "fail", message))
                q.put(("log", "✗ " + os.path.basename(inp) + " — " + core.tr_msg(message)))
            q.put(("run_summary", processed, total, saved))

        try:
            if single_fn and total == 1:
                inp, out = tasks[0]
                q.put(("file", inp, "run", None))

                def progress(fraction, text):
                    q.put(("progress", min(0.99, fraction), text))
                    q.put(("file", inp, "prog", fraction))
                result, hint = single_fn(inp, out, progress)
                handle(result, self._real_out(hint))
            elif workers > 1 and total > 1:
                q.put(("log", f"{t('run_parallel')}{min(workers, total)}"))
                with core.get_executor(max_workers=min(workers, total)) as executor:
                    def job(inp, out):
                        if core.stop_flag.is_set():
                            return inp, False, "stopped", 0, 0
                        q.put(("file", inp, "run", None))
                        return serial_fn(inp, out, lambda fraction, text: q.put(("file", inp, "prog", fraction)))
                    futures = {executor.submit(job, inp, out): (inp, out) for inp, out in tasks}
                    self._futures = list(futures)
                    for future in as_completed(futures):
                        if core.stop_flag.is_set():
                            for pending in futures:
                                pending.cancel()
                            break
                        inp, out = futures[future]
                        try:
                            result = future.result()
                        except Exception as error:
                            result = (inp, False, str(error)[:120], 0, 0)
                        handle(result, self._real_out(out))
                        q.put(("progress", processed / total, f"{processed}/{total}"))
            else:
                # one headless PDF process is reused for a serial batch too
                with core.get_executor(max_workers=1) as executor:
                    for index, (inp, out) in enumerate(tasks):
                        if core.stop_flag.is_set():
                            break
                        q.put(("file", inp, "run", None))

                        def progress(fraction, text, i=index, path=inp):
                            q.put(("progress", min(0.99, (i + fraction) / total), text))
                            q.put(("file", path, "prog", fraction))
                        result = executor.submit(serial_fn, inp, out, progress).result()
                        handle(result, self._real_out(out))
                        q.put(("progress", processed / total, f"{processed}/{total}"))
            # Second chance once every file is done and nothing of ours reads
            # them any more; what still fails is reported, not left silently.
            not_moved = 0
            for inp in busy_originals:
                if not os.path.isfile(inp):
                    continue
                if core.move_to_original(inp, 5.0) if move else core.protect_original(inp, 5.0):
                    moved += 1
                else:
                    not_moved += 1
                    q.put(("log", "⚠ " + t("orig_busy").format(name=os.path.basename(inp))))
            if not core.app_closing.is_set():
                core.add_history({"time": datetime.now().strftime("%d.%m %H:%M"), "mode": mode,
                                  "count": changed + unchanged, "saved_mb": round(saved / 1048576, 2),
                                  "folder": folder, "names": names})
            core.cleanup_batch_temp()
            if core.stop_flag.is_set():
                q.put(("stopped", None))
            else:
                q.put(("done", {"ok": changed + unchanged, "total": total, "saved": saved,
                                "changed": changed, "unchanged": unchanged, "failed": failed,
                                "warnings": warnings, "processed": processed, "moved": moved,
                                "not_moved": not_moved, "folder": folder}))
        except Exception as error:
            core._log_exc("batch worker", error)
            q.put(("error", str(error)[:300]))

    # ---- messages from worker threads (window thread only) ---------------------------
    def drain_messages(self, budget: float = 0.012):
        deadline = time.perf_counter() + budget
        try:
            while time.perf_counter() < deadline:
                self.handle_message(self.msg_queue.get_nowait())
        except queue.Empty:
            pass
        except Exception as error:
            core._log_exc("poll", error)

    def finish_run(self, status_key: str, kind: str):
        self.is_running = False
        self._edit_busy = False
        self._recovery_busy = False
        self._futures = []
        self.ui_running(False)
        self.ui_status(core.t(status_key), kind)

    def handle_message(self, item):
        t = core.t
        kind = item[0]
        if kind == "progress":
            if self._busy:
                self._busy = False
                self.ui_busy(False)
            self.ui_progress(item[1], item[2])
        elif kind == "busy":
            if bool(item[1]) != self._busy:
                self._busy = bool(item[1])
                self.ui_busy(self._busy)
        elif kind == "log":
            self._log(item[1])
        elif kind == "thumb":
            self.ui_thumb(item[1], item[2], item[3])
        elif kind == "badge":
            self.ui_badge(item[1])
        elif kind == "toast":
            folder = item[3]
            action = (t("history_open"), folder) if folder and os.path.isdir(folder) else None
            self.show_toast(item[1], item[2], action)
        elif kind == "op_end":
            self.is_running = False
            self.ui_running(False)
            self.ui_progress(1.0)
            self.ui_status(t("done"), "ok")
        elif kind == "file":
            self.set_state(item[1], item[2], item[3])
        elif kind == "file_all":
            for path in item[1]:
                self.set_state(path, "queued", None)
        elif kind == "file_result":
            self.retarget(item[1], item[2])
        elif kind == "run_summary":
            done, total, saved = item[1], item[2], item[3]
            self.ui_summary(t("sum_run").format(done=done, total=total, size=core.human_size(saved)))
        elif kind == "done":
            payload = item[1] or {}
            warning = bool(payload.get("failed") or payload.get("warnings") or payload.get("not_moved"))
            self.finish_run("done", "warn" if warning else "ok")
            self.ui_progress(1.0)
            self.ui_summary(t("run_result").format(
                done=payload.get("processed", 0), total=payload.get("total", 0),
                changed=payload.get("changed", 0), unchanged=payload.get("unchanged", 0),
                failed=payload.get("failed", 0), size=core.human_size(payload.get("saved", 0))))
            if core.load_settings().get("sound", True):
                core.play_sound()
            folder = payload.get("folder") or ""
            action = (t("history_open"), folder) if folder and os.path.isdir(folder) else None
            text = t("toast_done").format(ok=payload.get("ok", 0), total=payload.get("total", 0),
                                          size=core.human_size(payload.get("saved", 0)))
            if payload.get("not_moved"):
                text += "\n" + t("toast_orig_busy").format(n=payload["not_moved"])
            self.show_toast(text, "warn" if warning else "ok", action)
        elif kind == "stopped":
            self.finish_run("stopped", "warn")
            self.show_toast(t("stopped"), "warn")
        elif kind == "error":
            self.finish_run("error", "err")
            if item[1]:
                self.show_toast(str(item[1]), "err")
        else:
            self.ui_section_message(item)

    def leave(self):
        """The window is closing or rebuilding: stop work and keep settings."""
        if self.is_running:
            core.stop_flag.set()
            try:
                core.kill_active_processes()
            except Exception:
                pass
        settings = None
        try:
            settings = self.collect_settings()
        except Exception as error:
            core._log_exc("collect on leave", error)
        if isinstance(settings, dict):
            try:
                core.save_settings(settings)
            except Exception as error:
                core._log_exc("save on leave", error)
