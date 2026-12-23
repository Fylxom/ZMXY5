"""winpath：Windows 自带程序的完整路径；登记定时、打开主程序、授权目录、打开文件夹都用它。"""

import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from zmxy import cli, license_store, scheduling, winpath


@unittest.skipUnless(os.name == "nt", "只有 Windows 有这些程序")
class WinPath(unittest.TestCase):
    def test_paths_are_absolute_and_exist(self):
        for path in (winpath.powershell(), winpath.icacls(), winpath.explorer()):
            self.assertTrue(Path(path).is_absolute() and Path(path).is_file(), path)

    def test_environment_cannot_move_them(self):
        """环境变量被改过也还是系统自己的文件夹。"""
        real = winpath.powershell()
        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\fake", "windir": r"C:\fake"}):
            self.assertEqual(winpath.powershell(), real)

    def test_callers_use_the_full_path(self):
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with mock.patch.object(subprocess, "run", return_value=done) as run:
            cli.launch()
            license_store._grant_users_modify(Path("x"))
            scheduling.register("x", None)
        self.assertEqual([c.args[0][0] for c in run.call_args_list], [winpath.powershell(), winpath.icacls(), winpath.powershell()])


if __name__ == "__main__":
    unittest.main()
