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
from concurrent.futures import FIRST_COMPLETED, wait
from datetime import datetime
from typing import Callable, List, Optional

import NexusPDFOptimizer as core

def file_section(ext):
    if ext == ".pdf":
        return "pdf"
    if ext in core.IMAGE_EXTS:
        return "img"
    if ext in core.VIDEO_EXTS:
        return "vid"
    return None


def classify_paths(paths: List[str]) -> Optional[str]:
    """Section that should receive dropped/forwarded paths: the majority of
    PDF / picture / video files decides (folders are sampled, 200 entries)."""
    counts = {"pdf": 0, "img": 0, "vid": 0}

    def bump(ext):
        key = file_section(ext)
        if key:
            counts[key] += 1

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


def plan_output(inp, extension, outdir, template, reserved=None):
    """One naming rule for the preview and the worker's frozen settings."""
    output = os.path.join(outdir or os.path.dirname(inp), core.apply_rename(template, inp) + extension)
    same = not outdir and os.path.normcase(os.path.abspath(output)) == os.path.normcase(os.path.abspath(inp))
    if same:
        output = os.path.splitext(inp)[0] + ".__nexus_tmp__" + extension
    return core.next_output(output, reserved), same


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
        self._selected: set = set()
        self._sizes: dict = {}
        self._states: dict = {}
        self._added_seq: dict = {}
        self._positions = {}
        self._originals = {}
        self._details = {}
        self._batch_paths = []
        self._force_all = False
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
    def ui_other_files(self, groups, added, skipped): pass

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

    # ---- file list -----------------------------------------------------------------
    def _append_entries(self, entries, *, sort=True):
        fresh = []
        for path, size in entries:
            if path in self._positions:
                continue
            self._positions[path] = len(self.files)
            self.files.append(path)
            self._seq_counter += 1
            self._added_seq[path] = self._seq_counter
            self._sizes[path] = size
            self._states[path] = "new"
            fresh.append(path)
        if fresh:
            self.ui_files_added(fresh)
            if sort:
                self.apply_sort(self.sort_mode())
            self.ui_count_changed()
        return fresh

    def add_paths(self, paths: List[str]) -> List[str]:
        if not paths:
            return []
        paths = [os.path.normpath(os.fspath(p)) for p in paths]
        # Small directly supplied lists are immediately available to callers.
        # Directory traversal, large drops and network paths run off the GUI.
        if len(paths) > 320 or any(os.path.splitext(p)[1].lower() not in self.EXTS
                                   or p.startswith(("//", "\\")) for p in paths):
            return self.import_paths(paths)
        entries = []
        for path in paths:
            try:
                if os.path.isdir(path):
                    return self.import_paths(paths)
                entries.append((path, os.path.getsize(path)))
            except OSError:
                continue
        fresh = self._append_entries(entries)
        self._log(f"+ {len(fresh)}")
        return fresh

    def import_paths(self, paths):
        if not self._can_begin():
            return []
        self.is_running = True
        self.ui_running(True)
        self.ui_status(core.t("discovering"))
        self.ui_busy(True)
        self._import_added = 0
        self._start_task(self._read_paths, (tuple(paths), self.opt_recurse()), name="import")
        return []

    def _read_paths(self, paths, recurse):
        batch = []
        other = {}
        skipped = 0

        def accept(path):
            nonlocal skipped
            ext = os.path.splitext(path)[1].lower()
            key = file_section(ext)
            if key is None:
                skipped += 1
                return
            try:
                size = os.path.getsize(path)
                if ext not in self.EXTS:
                    other.setdefault(key, []).append((path, size))
                    return
                batch.append((path, size))
            except OSError:
                skipped += 1
            if len(batch) == 256:
                self.msg_queue.put(("import_rows", batch.copy()))
                batch.clear()

        def inaccessible(_error):
            nonlocal skipped
            skipped += 1

        for path in paths:
            if core.stop_flag.is_set():
                break
            path = os.path.normpath(path)
            if not os.path.isdir(path):
                accept(path)
                continue
            for folder, dirs, names in os.walk(path, onerror=inaccessible):
                dirs[:] = [d for d in dirs if d.lower() != "original"] if recurse else []
                for name in names:
                    if core.stop_flag.is_set():
                        break
                    if not name.startswith("_original_"):
                        accept(os.path.join(folder, name))
                if core.stop_flag.is_set():
                    break
        self.msg_queue.put(("import_rows", batch))
        self.msg_queue.put(("import_end", skipped, core.stop_flag.is_set(), other))

    def _reindex(self):
        self._positions = {p: i for i, p in enumerate(self.files)}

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
            self._reindex()
            self.ui_order_changed()

    def remove_selected(self):
        if self.is_running:
            return
        targets = [p for p in self.files if p in self._selected]
        if not targets:
            return
        self._forget_many(targets)
        self.ui_files_removed(targets)
        self.ui_count_changed()

    def clear_files(self):
        if self.is_running:
            return
        gone = list(self.files)
        self._forget_many(gone)
        self._selected.clear()
        self.ui_files_removed(gone)
        self.ui_count_changed()

    def _forget_many(self, paths):
        """_forget for many paths in one pass (10 000 files: no quadratic list.remove)."""
        gone = set(paths)
        for path in gone:
            self._originals.pop(path, None)
            self._details.pop(path, None)
            self._sizes.pop(path, None)
            self._added_seq.pop(path, None)
            self._states.pop(path, None)
            self._selected.discard(path)
        self.files[:] = [p for p in self.files if p not in gone]
        self._reindex()

    def retarget(self, old, new, original=None, size=None):
        """Remember the actual pair, even when publishing under the old name."""
        new = os.path.normpath(new)
        if old not in self._positions:
            return
        if old != new:
            if new in self._positions:
                self._forget_many([old])
                self.ui_files_removed([old])
                self.ui_count_changed()
                return
            row = self._positions.pop(old)
            self.files[row] = new
            self._positions[new] = row
            for table in (self._added_seq, self._states, self._details):
                if old in table:
                    table[new] = table.pop(old)
            self._sizes.pop(old, None)
            self._originals.pop(old, None)
            if old in self._selected:
                self._selected.discard(old)
                self._selected.add(new)
            self.ui_row_retarget(old, new)
        self._sizes[new] = size or 0
        self._originals[new] = original or old

    def pending_paths(self, all_files=False):
        selected = self._selected
        return [path for path in self.files
                if (all_files or not selected or path in selected)
                and self._states.get(path) not in ("done", "warn")]

    def set_state(self, path: str, state: str, data=None):
        current = self._states.get(path)
        if current is None:
            return
        if state == "queued" and current in ("done", "warn", "unchanged", "limit", "fail"):
            return
        self._states[path] = state
        self._details[path] = data
        self.ui_row_state(path, state, data)

    # ---- batch -----------------------------------------------------------------------
    def _preflight_files(self, snapshot, outdir):
        """Worker-side checks. Never consult widgets from here."""
        q = self.msg_queue
        ok = []
        skipped = 0
        for path in snapshot:
            if core.stop_flag.is_set():
                return []
            keep, messages = core.filter_existing_files([path])
            if keep:
                ok.append(path)
            else:
                skipped += 1
                q.put(("file", path, "fail", messages[0] if messages else "err_not_found"))
                if skipped <= 15:
                    q.put(("log", "⚠ " + messages[0]))
        if skipped > 15:
            q.put(("log", f"⚠ … +{skipped - 15}"))
        if not ok:
            q.put(("error", core.t("no_avail_files")))
            return []
        folder = outdir or os.path.dirname(os.path.abspath(ok[0]))
        writable, error = core.ensure_writable_dir(folder)
        if not writable:
            q.put(("error", error or core.t("err_no_access")))
            return []
        average = sum(os.path.getsize(p) for p in ok[:20]) // min(20, len(ok))
        if not core.ensure_disk_space(os.path.join(folder, "probe"), average + 10 * 1024 * 1024):
            q.put(("error", core.t("disk_low")))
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
        pending = self.pending_paths(self._force_all)
        if not pending:
            self.show_toast(core.t("all_processed"), "warn")
            return False
        self._batch_paths = pending
        snapshot = list(pending)
        outdir = self._outdir()
        if outdir:
            self._log("ℹ " + core.t("outdir_note"))
        self.is_running = True
        self.ui_running(True)
        self.ui_progress(0.0, core.t("preparing"))
        self._log(f"——— {mode} ———")
        move = bool(self.opt_move()) and not outdir
        template = (self.opt_template() or "").strip()
        self._start_task(self._batch_worker,
                         args=(snapshot, ext_fn, serial_fn, workers, mode, single_fn, outdir, move, template),
                         name="batch")
        return True

    def _batch_worker(self, snapshot, ext_fn, serial_fn, workers, mode, single_fn, outdir, move, template):
        q = self.msg_queue
        t = core.t
        requested = len(snapshot)
        q.put(("file_all", list(snapshot)))
        snapshot = self._preflight_files(snapshot, outdir)
        if core.stop_flag.is_set():
            q.put(("stopped", None))
            return
        if not snapshot:
            return
        total = len(snapshot)
        if workers > 1 and total > 1:
            kind = {"PDF": "pdf", "Photo": "image", "Video": "video"}[mode]
            workers = core.resource_workers(min(workers, total), snapshot, kind, stop=core.stop_flag)
        changed = unchanged = warnings = saved = moved = 0
        failed = processed = requested - total
        names = []
        busy_originals = []
        folder = outdir or os.path.dirname(snapshot[0])
        tasks, planned = [], set()
        restore = set()
        for inp in snapshot:
            if core.stop_flag.is_set():
                q.put(("stopped", None))
                return
            out, same_name = plan_output(inp, ext_fn(inp), outdir, template, planned)
            if same_name:
                restore.add(inp)
            tasks.append((inp, out))

        def handle(result, hint):
            nonlocal changed, unchanged, failed, warnings, saved, moved, processed
            inp, ok, message, orig, new = result
            if message == "stopped":
                return
            processed += 1
            if ok:
                changed += 1
                saved += max(0, orig - new)
                warning = message == "OK_TARGET_MISSED"
                warnings += int(warning)
                q.put(("file", inp, "warn" if warning else "done", (orig, new)))
                q.put(("log", f"✓ {os.path.basename(inp)}  {core.human_size(orig)} → {core.human_size(new)}"))
                if warning:
                    q.put(("log", "⚠ " + t("target_missed")))
                original, result_path = inp, hint
                if not outdir:
                    original, result_path = core.finalize_output(inp, hint, move, restore_name=inp in restore,
                                                               reserved=planned)
                    if not original and os.path.isfile(inp):
                        busy_originals.append((inp, result_path))
                    moved += int(bool(original and original != inp))
                names.append(os.path.basename(result_path))
                q.put(("file_result", inp, result_path, original or inp, new))
            elif message == "err_target_unreachable":
                warnings += 1
                q.put(("file", inp, "limit", None))
                q.put(("log", "⚠ " + os.path.basename(inp) + " — " + core.tr_msg(message)))
            elif message == "err_no_gain":
                unchanged += 1
                q.put(("file", inp, "unchanged", None))
                q.put(("log", "○ " + os.path.basename(inp) + " — " + t("already_optimized")))
            elif message != "stopped":
                failed += 1
                q.put(("file", inp, "fail", message))
                q.put(("log", "✗ " + os.path.basename(inp) + " — " + core.tr_msg(message)))
            q.put(("run_summary", processed, requested, saved))

        try:
            if single_fn and total == 1:
                inp, out = tasks[0]
                q.put(("file", inp, "run", None))

                def progress(fraction, text):
                    q.put(("progress", min(0.99, fraction), text))
                    q.put(("file", inp, "prog", fraction))
                result, hint = single_fn(inp, out, progress)
                handle(result, hint)
            elif workers > 1 and total > 1:
                q.put(("log", f"{t('run_parallel')}{min(workers, total)}"))
                with core.get_executor(max_workers=min(workers, total)) as executor:
                    def job(inp, out):
                        if core.stop_flag.is_set():
                            return inp, False, "stopped", 0, 0
                        q.put(("file", inp, "run", None))
                        return serial_fn(inp, out, lambda fraction, text: q.put(("file", inp, "prog", fraction)))
                    # Bound queued work. Drain results already committed before
                    # cancellation even when the stop flag wins the race.
                    remaining = iter(tasks)
                    active = {}

                    def fill():
                        while len(active) < workers and not core.stop_flag.is_set():
                            pair = next(remaining, None)
                            if pair is None:
                                return
                            active[executor.submit(job, *pair)] = pair

                    fill()
                    while active:
                        completed, _ = wait(active, return_when=FIRST_COMPLETED)
                        for future in completed:
                            inp, out = active.pop(future)
                            try:
                                result = future.result()
                            except core.ProcessingCancelled:
                                continue
                            except Exception as error:
                                result = (inp, False, str(error)[:120], 0, 0)
                            handle(result, out)
                            q.put(("progress", processed / requested, f"{processed}/{requested}"))
                        fill()
            else:
                # one headless PDF process is reused for a serial batch too
                with core.get_executor(max_workers=1) as executor:
                    for inp, out in tasks:
                        if core.stop_flag.is_set():
                            break
                        q.put(("file", inp, "run", None))

                        def progress(fraction, text, i=processed, path=inp):
                            q.put(("progress", min(0.99, (i + fraction) / requested), text))
                            q.put(("file", path, "prog", fraction))
                        result = executor.submit(serial_fn, inp, out, progress).result()
                        handle(result, out)
                        q.put(("progress", processed / requested, f"{processed}/{requested}"))
            # Second chance once every file is done and nothing of ours reads
            # them any more; what still fails is reported, not left silently.
            not_moved = 0
            for inp, result_path in busy_originals:
                if core.stop_flag.is_set() or not os.path.isfile(inp):
                    continue
                actual = core.archive_original(inp, move, 5.0, planned)
                if actual:
                    q.put(("retained", result_path, actual))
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
                q.put(("done", {"ok": changed + unchanged, "total": requested, "saved": saved,
                                "changed": changed, "unchanged": unchanged, "failed": failed,
                                "warnings": warnings, "processed": processed, "moved": moved,
                                "not_moved": not_moved, "folder": folder}))
        except core.ProcessingCancelled:
            q.put(("stopped", None))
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

    def set_queued(self, paths):
        for path in paths:
            self.set_state(path, "queued")

    def finish_run(self, status_key: str, kind: str):
        self._batch_paths = []
        self.is_running = False
        self._edit_busy = False
        self._recovery_busy = False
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
        elif kind == "import_rows":
            self._import_added += len(self._append_entries(item[1], sort=False))
        elif kind == "import_end":
            self.apply_sort(self.sort_mode())
            self.ui_busy(False)
            self.finish_run("stopped" if item[2] else "ready", "warn" if item[2] else "ok")
            self.ui_count_changed()
            if item[3] and not item[2]:
                self.ui_other_files(item[3], self._import_added, item[1])
            else:
                self.show_toast(t("import_report").format(n=self._import_added, skipped=item[1]),
                                "warn" if item[1] or item[2] else "ok")
        elif kind == "file_all":
            self.set_queued(item[1])
        elif kind == "file_result":
            self.retarget(*item[1:])
        elif kind == "retained":
            if item[1] in self._originals:
                self._originals[item[1]] = item[2]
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
        elif kind in ("stopped", "error"):
            if self._batch_paths:
                self._finish_interrupted()
            if kind == "stopped":
                self.finish_run("stopped", "warn")
                self.show_toast(t("stopped"), "warn")
                return
            self.finish_run("error", "err")
            if item[1]:
                self.show_toast(str(item[1]), "err")
        else:
            self.ui_section_message(item)

    def _finish_interrupted(self):
        interrupted = pending = 0
        for path in self._batch_paths:
            state = self._states.get(path)
            if state in ("run", "prog"):
                self.set_state(path, "interrupted")
                interrupted += 1
            elif state in ("new", "queued"):
                self.set_state(path, "new")
                pending += 1
        self.ui_summary(core.t("stopped_summary").format(
            completed=len(self._batch_paths) - interrupted - pending, active=interrupted, pending=pending))

    def leave(self):
        """The window is closing or rebuilding: keep settings."""
        if self.is_running:
            core.stop_flag.set()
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
