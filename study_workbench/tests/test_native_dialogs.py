from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import workbench.platform.pickers as pickers  # noqa: E402


CREATE_NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


class FakeCompletedProcess:
    """Minimal subprocess.CompletedProcess stand-in with raw bytes output."""

    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def fake_result(stdout: bytes = b"", returncode: int = 0, stderr: bytes = b"") -> FakeCompletedProcess:
    return FakeCompletedProcess(returncode=returncode, stdout=stdout, stderr=stderr)


class PickerOutputParsingTests(unittest.TestCase):
    def test_utf8_path_bytes_are_decoded(self):
        raw = "D:\\外刊精读\\文章 库".encode("utf-8")
        self.assertEqual(pickers._parse_picker_stdout(raw), "D:\\外刊精读\\文章 库")

    def test_bom_and_crlf_are_stripped(self):
        raw = b"\xef\xbb\xbf  C:\\Users\\\xe5\xbc\xa0\xe4\xb8\x89\\articles\r\n"
        self.assertEqual(pickers._parse_picker_stdout(raw), "C:\\Users\\张三\\articles")

    def test_empty_output_means_cancel(self):
        self.assertIsNone(pickers._parse_picker_stdout(b""))
        self.assertIsNone(pickers._parse_picker_stdout(b" \r\n\t"))
        self.assertIsNone(pickers._parse_picker_stdout(None))

    def test_invalid_utf8_is_replaced_instead_of_raising(self):
        decoded = pickers._parse_picker_stdout(b"\xff\xfeC:\\path")
        self.assertIsNotNone(decoded)
        self.assertIn("\ufffd", decoded or "")

    def test_plain_text_output_is_accepted(self):
        self.assertEqual(pickers._parse_picker_stdout("/Users/me/Articles\n"), "/Users/me/Articles")


class PickerCommandConstructionTests(unittest.TestCase):
    def test_macos_directory_command_keeps_osascript_prompt(self):
        command = pickers._macos_picker_command("directory")
        self.assertEqual(command[:2], ["osascript", "-e"])
        self.assertIn("choose folder", command[2])
        self.assertIn("选择外刊精读文章库", command[2])

    def test_macos_file_command_keeps_osascript_prompt(self):
        command = pickers._macos_picker_command("file")
        self.assertEqual(command[:2], ["osascript", "-e"])
        self.assertIn("choose file", command[2])
        self.assertIn("选择本地词典文件", command[2])
        self.assertNotIn("choose folder", command[2])

    def test_windows_directory_command_uses_sta_powershell_and_folder_browser(self):
        command = pickers._windows_powershell_picker_command("powershell.exe", "directory")
        self.assertIn("powershell", command[0].lower())
        self.assertEqual(command[1:3], ["-NoProfile", "-STA"])
        self.assertEqual(command[3], "-Command")
        script = command[4]
        self.assertIn("System.Windows.Forms.FolderBrowserDialog", script)
        self.assertIn("[Console]::OutputEncoding", script)
        self.assertIn("UTF8", script)
        self.assertIn("SelectedPath", script)
        self.assertIn("选择外刊精读文章库", script)
        self.assertNotIn("OpenFileDialog", script)

    def test_windows_file_command_uses_sta_powershell_and_open_file_dialog(self):
        command = pickers._windows_powershell_picker_command("powershell.exe", "file")
        self.assertIn("powershell", command[0].lower())
        self.assertEqual(command[1:3], ["-NoProfile", "-STA"])
        script = command[4]
        self.assertIn("System.Windows.Forms.OpenFileDialog", script)
        self.assertIn("[Console]::OutputEncoding", script)
        self.assertIn("FileName", script)
        self.assertIn("选择本地词典文件", script)
        self.assertNotIn("FolderBrowserDialog", script)

    def test_windows_script_only_prints_selected_path(self):
        directory_script = pickers._windows_picker_script("directory")
        file_script = pickers._windows_picker_script("file")
        self.assertEqual(directory_script.count("[Console]::Out.WriteLine"), 1)
        self.assertEqual(file_script.count("[Console]::Out.WriteLine"), 1)
        self.assertIn("exit 1", directory_script)
        self.assertIn("exit 1", file_script)

    def test_tkinter_fallback_uses_current_python_and_filedialog(self):
        command = pickers._tkinter_picker_command("directory")
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[1], "-c")
        script = command[2]
        self.assertIn("filedialog.askdirectory", script)
        self.assertIn("选择外刊精读文章库", script)
        self.assertIn("stdout", script)
        file_script = pickers._tkinter_picker_command("file")[2]
        self.assertIn("filedialog.askopenfilename", file_script)
        self.assertIn("选择本地词典文件", file_script)

    def test_linux_dialog_commands(self):
        zenity_directory = pickers._zenity_picker_command("/usr/bin/zenity", "directory")
        self.assertEqual(zenity_directory[:2], ["/usr/bin/zenity", "--file-selection"])
        self.assertIn("--directory", zenity_directory)
        self.assertIn("选择外刊精读文章库", zenity_directory)
        zenity_file = pickers._zenity_picker_command("/usr/bin/zenity", "file")
        self.assertNotIn("--directory", zenity_file)
        self.assertIn("选择本地词典文件", zenity_file)
        kdialog_directory = pickers._kdialog_picker_command("/usr/bin/kdialog", "directory")
        self.assertEqual(kdialog_directory[1], "--getexistingdirectory")
        self.assertIn("选择外刊精读文章库", kdialog_directory)
        kdialog_file = pickers._kdialog_picker_command("/usr/bin/kdialog", "file")
        self.assertEqual(kdialog_file[1], "--getopenfilename")


class PickerProviderTests(unittest.TestCase):
    def test_macos_only_uses_osascript(self):
        with patch.object(pickers.sys, "platform", "darwin"):
            providers = pickers._picker_providers("directory")
        self.assertEqual([provider.name for provider in providers], ["osascript"])
        self.assertEqual(providers[0].canceled_returncodes, frozenset({1}))

    def test_windows_prefers_powershell_then_tkinter(self):
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value="C:\\Windows\\powershell.exe"
        ):
            providers = pickers._picker_providers("file")
        self.assertEqual([provider.name for provider in providers], ["Windows PowerShell", "tkinter"])
        self.assertIn("OpenFileDialog", providers[0].command[-1])
        self.assertEqual(providers[1].command[0], sys.executable)

    def test_windows_without_powershell_falls_back_to_tkinter(self):
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value=None
        ):
            providers = pickers._picker_providers("directory")
        self.assertEqual([provider.name for provider in providers], ["tkinter"])

    def test_linux_tries_zenity_kdialog_then_tkinter(self):
        executables = {"zenity": "/usr/bin/zenity", "kdialog": "/usr/bin/kdialog"}

        def which(name: str):
            return executables.get(name)

        with patch.object(pickers.sys, "platform", "linux"), patch.object(
            pickers.shutil, "which", side_effect=which
        ):
            providers = pickers._picker_providers("directory")
        self.assertEqual([provider.name for provider in providers], ["zenity", "kdialog", "tkinter"])
        self.assertEqual(providers[0].canceled_returncodes, frozenset({1}))
        self.assertEqual(providers[1].canceled_returncodes, frozenset({1}))


class ChooseDirectoryTests(unittest.TestCase):
    def test_macos_selected_path_is_returned(self):
        selected_path = "/Users/张三/文章 库"
        with patch.object(pickers.sys, "platform", "darwin"), patch.object(
            pickers.subprocess, "run", return_value=fake_result(stdout=selected_path.encode("utf-8") + b"\n")
        ) as run:
            selected = pickers.choose_directory()
        self.assertEqual(selected, selected_path)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        self.assertIn("选择外刊精读文章库", command[-1])
        self.assertEqual(run.call_args.kwargs["timeout"], 300)
        self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_macos_cancel_returns_none(self):
        canceled = fake_result(returncode=1, stderr="execution error: User canceled. (-128)".encode("utf-8"))
        with patch.object(pickers.sys, "platform", "darwin"), patch.object(
            pickers.subprocess, "run", return_value=canceled
        ):
            self.assertIsNone(pickers.choose_directory())

    def test_windows_selected_chinese_path_is_decoded(self):
        selected_path = "D:\\外刊精读\\文章 库"
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value="powershell.exe"
        ), patch.object(
            pickers.subprocess, "run", return_value=fake_result(stdout=selected_path.encode("utf-8") + b"\r\n")
        ) as run:
            selected = pickers.choose_directory()
        self.assertEqual(selected, selected_path)
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["creationflags"], CREATE_NO_WINDOW)
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], 300)
        self.assertFalse(kwargs["check"])
        command = run.call_args.args[0]
        self.assertIn("powershell", command[0].lower())
        self.assertIn("-STA", command)
        self.assertIn("FolderBrowserDialog", command[-1])

    def test_windows_empty_stdout_means_cancel_without_fallback(self):
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value="powershell.exe"
        ), patch.object(pickers.subprocess, "run", return_value=fake_result(stdout=b"")) as run:
            self.assertIsNone(pickers.choose_directory())
        self.assertEqual(run.call_count, 1)

    def test_windows_powershell_failure_falls_back_to_tkinter(self):
        selected_path = "D:\\外刊精读\\文章 库"
        results = [
            fake_result(returncode=1, stderr=b"Add-Type : Cannot add type."),
            fake_result(stdout=selected_path.encode("utf-8")),
        ]
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value="powershell.exe"
        ), patch.object(pickers.subprocess, "run", side_effect=results) as run:
            selected = pickers.choose_directory()
        self.assertEqual(selected, selected_path)
        self.assertEqual(run.call_count, 2)
        fallback_command = run.call_args_list[1].args[0]
        self.assertEqual(fallback_command[0], sys.executable)
        self.assertIn("askdirectory", fallback_command[2])
        self.assertIn("选择外刊精读文章库", fallback_command[2])
        self.assertEqual(run.call_args_list[1].kwargs["creationflags"], CREATE_NO_WINDOW)

    def test_missing_picker_raises_library_error_with_manual_hint(self):
        with patch.object(pickers.sys, "platform", "linux"), patch.object(
            pickers.shutil, "which", return_value=None
        ), patch.object(pickers.subprocess, "run", side_effect=FileNotFoundError("no picker")):
            with self.assertRaises(pickers.LibraryError) as raised:
                pickers.choose_directory()
        message = str(raised.exception)
        self.assertTrue("手动" in message or "绝对路径" in message, message)
        self.assertEqual(raised.exception.status, 400)

    def test_timeout_raises_library_error_with_retry_hint(self):
        timeout_error = subprocess.TimeoutExpired(cmd="powershell", timeout=300)
        providers = [
            pickers._PickerProvider(
                "Windows PowerShell",
                pickers._windows_powershell_picker_command("powershell.exe", "directory"),
            )
        ]
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_picker_providers", return_value=providers
        ), patch.object(pickers.subprocess, "run", side_effect=timeout_error):
            with self.assertRaises(pickers.LibraryError) as raised:
                pickers.choose_directory()
        message = str(raised.exception)
        self.assertIn("超时", message)
        self.assertIn("手动", message)


class ChooseFileTests(unittest.TestCase):
    def test_macos_file_selection_uses_osascript(self):
        selected_path = "/Users/张三/词典 文件.json"
        with patch.object(pickers.sys, "platform", "darwin"), patch.object(
            pickers.subprocess, "run", return_value=fake_result(stdout=selected_path.encode("utf-8") + b"\n")
        ) as run:
            selected = pickers.choose_file()
        self.assertEqual(selected, selected_path)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        self.assertIn("choose file", command[-1])
        self.assertIn("选择本地词典文件", command[-1])

    def test_windows_file_selection_returns_utf8_path(self):
        selected_path = "D:\\词典\\本地 词典.json"
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value="powershell.exe"
        ), patch.object(
            pickers.subprocess, "run", return_value=fake_result(stdout=selected_path.encode("utf-8"))
        ) as run:
            selected = pickers.choose_file()
        self.assertEqual(selected, selected_path)
        command = run.call_args.args[0]
        self.assertIn("OpenFileDialog", command[-1])
        self.assertIn("选择本地词典文件", command[-1])
        self.assertEqual(run.call_args.kwargs["creationflags"], CREATE_NO_WINDOW)

    def test_windows_file_cancel_returns_none(self):
        with patch.object(pickers.sys, "platform", "win32"), patch.object(
            pickers, "_powershell_executable", return_value="powershell.exe"
        ), patch.object(pickers.subprocess, "run", return_value=fake_result(stdout=b"")):
            self.assertIsNone(pickers.choose_file())

    def test_missing_picker_raises_library_error_for_files(self):
        with patch.object(pickers.sys, "platform", "linux"), patch.object(
            pickers.shutil, "which", return_value=None
        ), patch.object(pickers.subprocess, "run", side_effect=FileNotFoundError("no picker")):
            with self.assertRaises(pickers.LibraryError) as raised:
                pickers.choose_file()
        message = str(raised.exception)
        self.assertTrue("手动" in message or "绝对路径" in message, message)
        self.assertIn("文件", message)


class PickerBoundaryTests(unittest.TestCase):
    def test_run_picker_command_classifies_canceled_exit_code(self):
        provider = pickers._PickerProvider("zenity", ["zenity", "--file-selection"], frozenset({1}))
        with patch.object(pickers.subprocess, "run", return_value=fake_result(returncode=1)):
            self.assertEqual(pickers._run_picker_command(provider).status, "canceled")

    def test_run_picker_command_classifies_missing_executable(self):
        provider = pickers._PickerProvider("zenity", ["zenity", "--file-selection"])
        with patch.object(pickers.subprocess, "run", side_effect=FileNotFoundError("missing")):
            result = pickers._run_picker_command(provider)
        self.assertEqual(result.status, "unavailable")
        self.assertIn("zenity", result.detail)

    def test_run_picker_command_reports_nonzero_exit_with_diagnostic(self):
        provider = pickers._PickerProvider("Windows PowerShell", ["powershell.exe", "-Command", "x"])
        with patch.object(
            pickers.subprocess, "run", return_value=fake_result(returncode=2, stderr=b"boom \xe4\xb8\xad")
        ):
            result = pickers._run_picker_command(provider)
        self.assertEqual(result.status, "error")
        self.assertIn("退出码 2", result.detail)
        self.assertIn("boom 中", result.detail)


if __name__ == "__main__":
    unittest.main()
