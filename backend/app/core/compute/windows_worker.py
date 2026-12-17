"""Start a Windows compute worker with a private inherited pipe."""

import os
from pathlib import Path
import subprocess
import sys


class WindowsWorker:
    def __init__(self, channel):
        import _winapi

        # Windows spawn in the desktop launcher can hang before Python reads
        # its startup pipe. Launch Python with only the worker endpoint inherited.
        environment = os.environ.copy()
        import_root = Path(__file__).resolve().parents[len(__package__.split("."))]
        environment["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(import_root), environment.get("PYTHONPATH"))))
        if sys.executable != sys._base_executable:
            environment["__PYVENV_LAUNCHER__"] = sys.executable
        current = _winapi.GetCurrentProcess()
        handle = _winapi.DuplicateHandle(current, channel.fileno(), current, 0,
                                        True, _winapi.DUPLICATE_SAME_ACCESS)
        try:
            self._process = subprocess.Popen(
                [sys._base_executable, "-m", f"{__package__}.windows_worker", str(handle)],
                env=environment, stdin=subprocess.DEVNULL, close_fds=True,
                startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]}),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        finally:
            _winapi.CloseHandle(handle)
        self.pid = self._process.pid

    @property
    def exitcode(self):
        return self._process.poll()

    def is_alive(self):
        return self.exitcode is None

    def join(self, timeout=None):
        try:
            self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass

    def terminate(self):
        self._process.terminate()

    kill = terminate


if __name__ == "__main__":
    from multiprocessing.connection import PipeConnection

    with PipeConnection(int(sys.argv[1])) as channel:
        entry, *args = channel.recv()
        entry(channel, *args)
