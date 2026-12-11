"""Cross-platform native file and directory pickers.

Kept in ``platform`` so the HTTP routes can ask for a path without depending
on the entry point. Every picker goes through ``subprocess.run``, which is the
single boundary tests patch.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from typing import NamedTuple

from workbench.core.errors import LibraryError


_CHOOSE_DIRECTORY_PROMPT = "选择外刊精读文章库"
_CHOOSE_FILE_PROMPT = "选择本地词典文件"
_CHOOSE_TIMEOUT_SECONDS = 300


class _PickerProvider(NamedTuple):
    """One native picker command candidate and its cancellation contract."""

    name: str
    command: list[str]
    canceled_returncodes: frozenset[int] = frozenset()


class _DialogResult(NamedTuple):
    """Classified outcome of running a single native picker command."""

    status: str  # selected | canceled | unavailable | error | timeout
    path: str | None = None
    detail: str = ""


def _picker_prompt(kind: str) -> str:
    return _CHOOSE_FILE_PROMPT if kind == "file" else _CHOOSE_DIRECTORY_PROMPT


def _picker_subject(kind: str) -> str:
    return "文件" if kind == "file" else "文件夹"


def _picker_action(kind: str) -> str:
    return "无法打开文件选择器" if kind == "file" else "无法打开文件夹选择器"


def _parse_picker_stdout(raw: bytes | bytearray | str | None) -> str | None:
    """Decode picker stdout as UTF-8 and return the selected path.

    Native dialogs print exactly one path; empty output means the user
    canceled. Decoding the raw bytes as UTF-8 keeps Chinese paths intact even
    when the Windows console code page is not UTF-8.
    """
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    text = text.lstrip("\ufeff").strip()
    return text or None


def _picker_detail(raw: bytes | bytearray | str | None, limit: int = 240) -> str:
    """Turn stderr / unexpected output into a short one-line diagnostic."""
    text = " ".join((_parse_picker_stdout(raw) or "").split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _macos_picker_command(kind: str) -> list[str]:
    verb = "choose file" if kind == "file" else "choose folder"
    script = f'POSIX path of ({verb} with prompt "{_picker_prompt(kind)}")'
    return ["osascript", "-e", script]


def _windows_picker_script(kind: str) -> str:
    """PowerShell (STA) script that shows a WinForms dialog and prints the path.

    Only the selected path is written to stdout, encoded as UTF-8; cancelling
    prints nothing and exits 0. Failures exit non-zero so the caller can fall
    back to tkinter.
    """
    prompt = _picker_prompt(kind)
    if kind == "file":
        dialog_lines = [
            "$dialog = New-Object System.Windows.Forms.OpenFileDialog",
            f"$dialog.Title = '{prompt}'",
            "$dialog.CheckFileExists = $true",
            "$dialog.Multiselect = $false",
            "$dialog.RestoreDirectory = $true",
        ]
        selected_expression = "$dialog.FileName"
    else:
        dialog_lines = [
            "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog",
            f"$dialog.Description = '{prompt}'",
            "$dialog.ShowNewFolderButton = $true",
        ]
        selected_expression = "$dialog.SelectedPath"
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "try {",
        "    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "    Add-Type -AssemblyName System.Windows.Forms",
    ]
    lines.extend(f"    {line}" for line in dialog_lines)
    lines.extend(
        [
            "    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {",
            f"        [Console]::Out.WriteLine({selected_expression})",
            "    }",
            "} catch {",
            "    [Console]::Error.WriteLine($_.Exception.Message)",
            "    exit 1",
            "}",
        ]
    )
    return "\n".join(lines)


def _windows_powershell_picker_command(powershell: str, kind: str) -> list[str]:
    return [powershell, "-NoProfile", "-STA", "-Command", _windows_picker_script(kind)]


_TKINTER_PICKER_SCRIPT = """\
import sys
import tkinter as tk
from tkinter import filedialog


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass
    path = filedialog.{dialog}({options})
    root.destroy()
    if path:
        stream = getattr(sys.stdout, "buffer", None)
        if stream is not None:
            stream.write(path.encode("utf-8"))
            stream.flush()
        else:
            sys.stdout.write(path)


main()
"""


def _tkinter_picker_command(kind: str) -> list[str]:
    dialog = "askopenfilename" if kind == "file" else "askdirectory"
    script = _TKINTER_PICKER_SCRIPT.format(
        dialog=dialog,
        options=f"title={_picker_prompt(kind)!r}",
    )
    return [sys.executable, "-c", script]


def _zenity_picker_command(zenity: str, kind: str) -> list[str]:
    command = [zenity, "--file-selection", "--title", _picker_prompt(kind)]
    if kind == "directory":
        command.append("--directory")
    return command


def _kdialog_picker_command(kdialog: str, kind: str) -> list[str]:
    option = "--getopenfilename" if kind == "file" else "--getexistingdirectory"
    return [kdialog, option, "--title", _picker_prompt(kind)]


def _powershell_executable() -> str | None:
    for candidate in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def _picker_providers(kind: str) -> list[_PickerProvider]:
    """Ordered native picker candidates for the current platform.

    macOS keeps the historical osascript prompt; Windows prefers PowerShell
    WinForms and falls back to tkinter; other platforms try zenity, kdialog and
    finally tkinter.
    """
    if sys.platform == "darwin":
        return [
            _PickerProvider(
                "osascript",
                _macos_picker_command(kind),
                frozenset({1}),
            )
        ]
    providers: list[_PickerProvider] = []
    if sys.platform == "win32":
        powershell = _powershell_executable()
        if powershell:
            providers.append(
                _PickerProvider(
                    "Windows PowerShell",
                    _windows_powershell_picker_command(powershell, kind),
                )
            )
    else:
        zenity = shutil.which("zenity")
        if zenity:
            providers.append(
                _PickerProvider(
                    "zenity",
                    _zenity_picker_command(zenity, kind),
                    frozenset({1}),
                )
            )
        kdialog = shutil.which("kdialog")
        if kdialog:
            providers.append(
                _PickerProvider(
                    "kdialog",
                    _kdialog_picker_command(kdialog, kind),
                    frozenset({1}),
                )
            )
    providers.append(_PickerProvider("tkinter", _tkinter_picker_command(kind)))
    return providers


def _dialog_creation_flags() -> int:
    if sys.platform != "win32":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


def _run_picker_command(
    provider: _PickerProvider,
    *,
    timeout: int = _CHOOSE_TIMEOUT_SECONDS,
) -> _DialogResult:
    """Run one native picker command and classify what happened.

    This is the only subprocess boundary for dialogs, so tests can patch
    ``subprocess.run`` without ever opening a real GUI.
    """
    try:
        completed = subprocess.run(
            provider.command,
            check=False,
            capture_output=True,
            timeout=timeout,
            creationflags=_dialog_creation_flags(),
        )
    except subprocess.TimeoutExpired:
        return _DialogResult("timeout", detail=f"{provider.name}响应超时（{timeout} 秒）")
    except (FileNotFoundError, OSError) as exc:
        return _DialogResult("unavailable", detail=f"{provider.name}不可用：{exc}")
    except Exception as exc:  # noqa: BLE001 - a dialog must never crash the HTTP thread
        return _DialogResult(
            "error",
            detail=f"{provider.name}启动失败：{type(exc).__name__}: {exc}",
        )
    returncode = int(getattr(completed, "returncode", 0) or 0)
    if returncode in provider.canceled_returncodes:
        return _DialogResult("canceled")
    if returncode != 0:
        detail = _picker_detail(getattr(completed, "stderr", b""))
        suffix = f"：{detail}" if detail else ""
        return _DialogResult(
            "error",
            detail=f"{provider.name}退出码 {returncode}{suffix}",
        )
    path = _parse_picker_stdout(getattr(completed, "stdout", b""))
    if not path:
        return _DialogResult("canceled")
    return _DialogResult("selected", path=path)


def _choose_native_path(kind: str) -> str | None:
    """Open the platform native picker and return the selected path.

    ``None`` means the user canceled. When every candidate fails, a
    user-facing Chinese ``LibraryError`` is raised instead of a bare exception.
    """
    action = _picker_action(kind)
    errors: list[str] = []
    unavailable: list[str] = []
    for provider in _picker_providers(kind):
        result = _run_picker_command(provider)
        if result.status == "selected":
            return result.path
        if result.status == "canceled":
            return None
        if result.status == "timeout":
            raise LibraryError(
                f"{action}：{result.detail}。请重试，或手动填写绝对路径。",
                500,
            )
        if result.status == "unavailable":
            if result.detail:
                unavailable.append(result.detail)
            continue
        if result.detail:
            errors.append(result.detail)
    if errors:
        raise LibraryError(
            f"{action}：{'；'.join(errors)}。请重试，或在设置中手动填写绝对路径。",
            500,
        )
    platform_note = sys.platform
    if unavailable:
        platform_note = f"{platform_note}，{'；'.join(unavailable)}"
    raise LibraryError(
        f"当前系统没有可用的{_picker_subject(kind)}选择器（{platform_note}）："
        "请直接在设置中手动填写绝对路径。",
        400,
    )


def choose_directory() -> str | None:
    """Ask the OS for a directory; returns None when the user cancels."""
    return _choose_native_path("directory")


def choose_file() -> str | None:
    """Ask the OS for a file; returns None when the user cancels."""
    return _choose_native_path("file")
