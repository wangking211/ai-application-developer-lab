"""Bounded local process-scope lifecycle, not a filesystem/network sandbox.

Windows uses an unnamed non-inheritable Job Object, assigned before the primary
thread resumes. POSIX observes and signals the original process group before
reaping its leader; a process that changes its session/group can escape.
Neither scope constitutes proof that a remote Docker daemon stopped a container.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time


class PosixScope:
    kind = "posix_process_group"

    def __init__(self, argv, *, cwd=None, env=None, merge_stderr=True):
        if signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
            raise RuntimeError("SIGCHLD must preserve the unreaped process leader")
        self.process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=(subprocess.STDOUT if merge_stderr else subprocess.DEVNULL),
                                        shell=False, start_new_session=True)
        self.pid = self.process.pid
        self.stdout = self.process.stdout
        self.exit_code = None
        self.empty_observed = False
        self.had_residual = None
        self.finished = False
        self._exit_ready = False
        self._kqueue = None
        self._waitid = all(hasattr(os, attr) for attr in
                           ("waitid", "P_PID", "WEXITED", "WNOHANG", "WNOWAIT"))
        if not self._waitid:
            try:
                import select
                self._kqueue = select.kqueue()
                event = select.kevent(self.pid, filter=select.KQ_FILTER_PROC,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_ENABLE | select.KQ_EV_ONESHOT,
                                      fflags=select.KQ_NOTE_EXIT)
                try:
                    self._kqueue.control([event], 0, 0)
                except ProcessLookupError:
                    # A very short-lived child can exit before registration.
                    # The unreaped leader still reserves its PID.
                    self._exit_ready = True
            except BaseException:
                self.finish(abnormal=True)
                self.close()
                raise

    def root_exited(self):
        if self.finished:
            return self.exit_code is not None
        if self._exit_ready:
            return True
        if self._waitid:
            self._exit_ready = os.waitid(os.P_PID, self.pid,
                                         os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        else:
            self._exit_ready = bool(self._kqueue.control(None, 1, 0))
        return self._exit_ready

    def _members(self):
        # Fixed system executable and format. No model-controlled arguments.
        # Keep the unreaped leader as a PID/PGID anchor until all signals finish.
        completed = subprocess.run(["/bin/ps", "-ax", "-o", "pid=", "-o", "pgid=", "-o", "stat="],
                                   capture_output=True, text=True, encoding="ascii", errors="strict",
                                   env={"PATH":"/usr/bin:/bin", "LC_ALL":"C"}, timeout=2, check=True)
        live = set()
        for line in completed.stdout.splitlines():
            pid, pgid, state = line.split()
            if int(pgid) == self.pid and not state.startswith(("Z", "X")):
                live.add(int(pid))
        return live

    def _signal(self, sig):
        try:
            os.killpg(self.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            # Darwin can return EPERM for a group containing only its
            # unreaped zombie leader. Accept only a fresh empty live-member
            # observation; permission errors with live members remain errors.
            if self._members():
                raise

    def finish(self, *, abnormal):
        if self.finished:
            return
        try:
            if self._waitid:
                try:
                    self.root_exited()
                except ChildProcessError:
                    self.finished = True
                    return
            try:
                self.had_residual = bool(self._members() - {self.pid})
            except (OSError, ValueError, subprocess.SubprocessError):
                self.had_residual = None
            # Always signal before wait()/poll() can reap the group leader.
            if abnormal or self.had_residual is not False:
                self._signal(signal.SIGTERM)
                end = time.monotonic() + 0.5
                while time.monotonic() < end:
                    try:
                        if not self._members():
                            break
                    except (OSError, ValueError, subprocess.SubprocessError):
                        break
                    time.sleep(0.05)
            self._signal(signal.SIGKILL)
            end = time.monotonic() + 2
            while True:
                try:
                    self.empty_observed = not self._members()
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.empty_observed = False
                    break
                if self.empty_observed or time.monotonic() >= end:
                    break
                time.sleep(0.05)
        finally:
            # No process-group signal is allowed after this reaping point.
            if not self.finished:
                self.finished = True
                try:
                    self.exit_code = self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.empty_observed = False

    def close(self):
        if self._kqueue is not None:
            self._kqueue.close()
            self._kqueue = None


if os.name == "nt":
    import _winapi
    import ctypes
    from ctypes import wintypes
    import msvcrt

    SIZE_T = ctypes.c_size_t
    DWORD = wintypes.DWORD
    HANDLE = wintypes.HANDLE

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong), ("LimitFlags", DWORD),
                    ("MinimumWorkingSetSize", SIZE_T), ("MaximumWorkingSetSize", SIZE_T),
                    ("ActiveProcessLimit", DWORD), ("Affinity", SIZE_T),
                    ("PriorityClass", DWORD), ("SchedulingClass", DWORD)]

    class IOCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IOCounters),
                    ("ProcessMemoryLimit", SIZE_T), ("JobMemoryLimit", SIZE_T),
                    ("PeakProcessMemoryUsed", SIZE_T), ("PeakJobMemoryUsed", SIZE_T)]

    class Accounting(ctypes.Structure):
        _fields_ = [(name, ctypes.c_longlong) for name in (
            "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime",
            "ThisPeriodTotalKernelTime")] + [(name, DWORD) for name in (
            "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses")]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def _api(name, result, *args):
        fn = getattr(kernel, name)
        fn.restype, fn.argtypes = result, args
        return fn

    create_job = _api("CreateJobObjectW", HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
    set_job = _api("SetInformationJobObject", wintypes.BOOL, HANDLE, ctypes.c_int,
                   ctypes.c_void_p, DWORD)
    assign_job = _api("AssignProcessToJobObject", wintypes.BOOL, HANDLE, HANDLE)
    resume_thread = _api("ResumeThread", DWORD, HANDLE)
    query_job = _api("QueryInformationJobObject", wintypes.BOOL, HANDLE, ctypes.c_int,
                     ctypes.c_void_p, DWORD, ctypes.POINTER(DWORD))
    terminate_job = _api("TerminateJobObject", wintypes.BOOL, HANDLE, ctypes.c_uint)

    def _check(success):
        if not success:
            raise ctypes.WinError(ctypes.get_last_error())


    class WindowsScope:
        kind = "windows_job_object"

        def __init__(self, argv, *, cwd=None, env=None, merge_stderr=True):
            self.job = None
            self.handle = None
            self.stdout = None
            self.exit_code = None
            self.empty_observed = False
            self.had_residual = None
            self.finished = False
            thread = None
            if not str(argv[0]).lower().endswith(".exe"):
                raise ValueError("Windows scoped execution requires a native .exe")
            try:
                self.job = create_job(None, None)
                _check(self.job)
                limits = ExtendedLimits()
                limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
                _check(set_job(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
                read_fd, write_fd = os.pipe()
                self.stdout = os.fdopen(read_fd, "rb")
                try:
                    with open(os.devnull, "rb") as stdin, open(os.devnull, "wb") as stderr:
                        h_in = msvcrt.get_osfhandle(stdin.fileno())
                        h_out = msvcrt.get_osfhandle(write_fd)
                        h_err = h_out if merge_stderr else msvcrt.get_osfhandle(stderr.fileno())
                        handles = list(dict.fromkeys([h_in,h_out,h_err]))
                        for handle in handles:
                            os.set_handle_inheritable(handle, True)
                        si = subprocess.STARTUPINFO()
                        si.dwFlags |= subprocess.STARTF_USESTDHANDLES
                        si.hStdInput, si.hStdOutput, si.hStdError = h_in, h_out, h_err
                        si.lpAttributeList = {"handle_list": handles}
                        self.handle, thread, self.pid, _ = _winapi.CreateProcess(
                            argv[0], subprocess.list2cmdline(argv), None, None, True,
                            0x4 | subprocess.CREATE_NEW_PROCESS_GROUP, env, cwd, si)
                finally:
                    os.close(write_fd)
                # No user instruction executes before this succeeds.
                _check(assign_job(self.job, self.handle))
                if resume_thread(thread) != 1:
                    raise RuntimeError("unexpected primary thread suspend count")
            except BaseException:
                if self.handle is not None:
                    try:
                        _winapi.TerminateProcess(self.handle, 1)
                        _winapi.WaitForSingleObject(self.handle, 2000)
                    except OSError:
                        pass
                self.close()
                if self.stdout is not None:
                    self.stdout.close()
                raise
            finally:
                if thread is not None:
                    _winapi.CloseHandle(thread)

        def root_exited(self):
            if self.finished:
                return self.exit_code is not None
            return _winapi.WaitForSingleObject(self.handle, 0) == _winapi.WAIT_OBJECT_0

        def _active(self):
            info = Accounting()
            _check(query_job(self.job, 1, ctypes.byref(info), ctypes.sizeof(info), None))
            return info.ActiveProcesses

        def finish(self, *, abnormal):
            if self.finished:
                return
            try:
                try:
                    self.had_residual = self._active() > (0 if self.root_exited() else 1)
                except OSError:
                    self.had_residual = None
                if abnormal or self.had_residual is not False:
                    _check(terminate_job(self.job, 1))
                limit = time.monotonic() + 3
                while time.monotonic() < limit:
                    if self._active() == 0:
                        self.empty_observed = True
                        break
                    time.sleep(0.05)
            except OSError:
                self.empty_observed = False
            finally:
                # Kill-on-close remains the fallback even if queries failed.
                if self.job is not None:
                    _winapi.CloseHandle(self.job)
                    self.job = None
                if _winapi.WaitForSingleObject(self.handle, 2000) == _winapi.WAIT_OBJECT_0:
                    self.exit_code = _winapi.GetExitCodeProcess(self.handle)
                else:
                    self.empty_observed = False
                self.finished = True

        def close(self):
            if self.job is not None:
                _winapi.CloseHandle(self.job)
                self.job = None
            if self.handle is not None:
                _winapi.CloseHandle(self.handle)
                self.handle = None


def spawn_scope(argv, *, cwd=None, env=None, merge_stderr=True):
    if os.name == "nt":
        # Windows system loader and side-by-side assemblies need SystemRoot.
        env = dict(os.environ if env is None else env)
        if "SystemRoot" in os.environ:
            env.setdefault("SystemRoot", os.environ["SystemRoot"])
        return WindowsScope(argv, cwd=cwd, env=env, merge_stderr=merge_stderr)
    return PosixScope(argv, cwd=cwd, env=env, merge_stderr=merge_stderr)


def execute_scope(scope, *, kind, timeout, max_output, success_status, cancelled,
                  process_observer=None, on_output=None):
    """Own one scope until cleanup and bounded output drain; report only observed facts."""
    import codecs
    import queue
    import threading

    chunks = queue.Queue(maxsize=64)
    stop_reader = threading.Event()
    reader_failed = threading.Event()
    parts = []
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    size = 0
    status = "running"
    stream_closed = False
    reader = None

    def offer(item):
        while not stop_reader.is_set():
            try:
                chunks.put(item, timeout=0.05)
                return
            except queue.Full:
                pass

    def read_output():
        try:
            for chunk in iter(lambda: scope.stdout.readline(8192), b""):
                offer(chunk)
                if stop_reader.is_set():
                    return
        except OSError:
            reader_failed.set()
        finally:
            scope.stdout.close()
            offer(None)

    try:
        if process_observer is not None:
            process_observer("process_root_spawned", {"kind":kind, "pid":scope.pid})
        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        drain_deadline = None
        while True:
            if cancelled():
                status = "cancelled"
                break
            if time.monotonic() >= deadline:
                status = "timed_out"
                break
            if not scope.finished and scope.root_exited():
                scope.finish(abnormal=False)
                drain_deadline = time.monotonic() + 1
            if scope.finished and stream_closed:
                break
            if drain_deadline is not None and time.monotonic() >= drain_deadline:
                status = "execution_uncertain"
                break
            try:
                chunk = chunks.get(timeout=0.05)
            except queue.Empty:
                continue
            if chunk is None:
                if reader_failed.is_set():
                    status = "execution_uncertain"
                    break
                stream_closed = True
                decoded = decoder.decode(b"", final=True)
            else:
                size += len(chunk)
                if size > max_output:
                    status = "output_limited"
                    break
                decoded = decoder.decode(chunk)
            if decoded:
                parts.append(decoded)
                if on_output is not None:
                    on_output(decoded)
        if status == "running":
            if (scope.exit_code is None or scope.empty_observed is not True
                    or scope.had_residual is not False):
                status = "execution_uncertain"
            else:
                status = success_status if scope.exit_code == 0 else "failed"
    finally:
        try:
            if not scope.finished:
                scope.finish(abnormal=True)
        finally:
            stop_reader.set()
            if reader is None:
                scope.stdout.close()
            else:
                reader.join(timeout=1)
            scope.close()
            evidence = {"kind":kind, "pid":scope.pid, "exit_code":scope.exit_code,
                        "process_tree_verified":False, "containment_kind":scope.kind,
                        "contained_scope_empty_observed":scope.empty_observed,
                        "scope_had_residual_processes":scope.had_residual,
                        "output_stream_closed":stream_closed}
            if process_observer is not None:
                process_observer("process_root_exited" if scope.exit_code is not None else "process_root_exit_unobserved",
                                 evidence)
    return {"status":status, "exit_code":scope.exit_code, "output":"".join(parts),
            "root_exit_observed":scope.exit_code is not None, "containment_kind":scope.kind,
            "contained_scope_empty_observed":scope.empty_observed,
            "scope_had_residual_processes":scope.had_residual,
            "output_stream_closed":stream_closed}
