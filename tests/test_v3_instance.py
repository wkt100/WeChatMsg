import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows 微信检测器')
class V3InstanceTest(unittest.TestCase):
    def test_detection_keeps_each_instance_pid(self):
        try:
            from wxManager.decrypt import wx_info_v3 as detector
        except ModuleNotFoundError as error:
            self.skipTest(f'缺少旧版依赖：{error.name}')

        pids = (101, 202)
        processes = [Mock(), Mock()]
        for process in processes:
            process.pattern_scan_module.return_value = []
        descriptor = SimpleNamespace(path='WeChatWin.dll', addr='100000')
        main_process = Mock()
        main_process.memory_maps.return_value = [descriptor]
        with (
            patch.object(detector, 'get_version', return_value='3.test'),
            patch.object(detector.psutil, 'Process', side_effect=lambda pid: SimpleNamespace(
                pid=pid, memory_maps=main_process.memory_maps, exe=lambda: 'WeChat.exe')),
            patch.object(detector.pythoncom, 'CoInitialize'),
            patch.object(detector.ctypes.windll, 'kernel32') as kernel,
            patch.object(detector, 'get_info_wxid', side_effect=['first', 'second']),
            patch.object(detector, 'get_wx_dir', side_effect=lambda username: username),
            patch.object(detector, 'get_exe_bit', return_value=64),
            patch.object(detector.pymem, 'Pymem', side_effect=processes) as pymem,
        ):
            accounts = [detector.dump_wechat_info_v3({'3.test': [0] * 5}, pid) for pid in pids]

        self.assertEqual([(account.pid, account.wxid) for account in accounts], [(101, 'first'), (202, 'second')])
        self.assertEqual(kernel.OpenProcess.call_args_list, [call(0x1F0FFF, False, pid) for pid in pids])
        self.assertEqual(pymem.call_args_list, [call(), call()])
        for process, pid in zip(processes, pids):
            process.open_process_from_id.assert_called_once_with(pid)
            process.close_process.assert_called_once_with()
