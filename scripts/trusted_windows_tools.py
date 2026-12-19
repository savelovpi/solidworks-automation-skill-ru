"""Resolve local Windows tools without searching a CAD project or the user's environment."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import stat


def _system_directory() -> Path:
    if os.name != "nt":
        raise OSError("Windows is required for this tool.")
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise OSError("Cannot locate the Windows system directory.")
    return Path(buffer.value)


# FILE_ATTRIBUTE_OFFLINE, FILE_ATTRIBUTE_RECALL_ON_OPEN, FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS.
_REMOTE_CONTENT = 0x1000 | 0x40000 | 0x400000


def trusted_path(path: Path, *, directory: bool = False) -> Path:
    """Check a fixed path from a trusted source, including all of its parent directories."""
    if not path.is_absolute() or ".." in path.parts:
        raise OSError("An absolute local installation path is required.")
    if os.name == "nt":
        if (len(path.drive) != 2 or not path.drive.endswith(":")
                or any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:])
                or ctypes.WinDLL("kernel32").GetDriveTypeW(path.anchor) != 3):  # DRIVE_FIXED
            raise OSError("Tools must reside on a local fixed drive.")
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        if attributes & _REMOTE_CONTENT:
            raise OSError(f"Refusing an offline installation path: {item}")
        if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(f"Refusing a linked installation path: {item}")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(f"Expected an installation directory: {path}")
    elif not stat.S_ISREG(info.st_mode):
        raise OSError(f"Expected an installed file: {path}")
    return path


def trusted_file(path: Path) -> Path:
    return trusted_path(path)


def windows_powershell() -> Path:
    return trusted_file(_system_directory() / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def program_files_directories() -> list[Path]:
    """Read machine-wide installation roots for both architectures."""
    if os.name != "nt":
        return []
    import winreg

    roots = []
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows\CurrentVersion",
                                0, winreg.KEY_READ | view) as key:
                for name in ("ProgramFilesDir", "ProgramFilesDir (x86)"):
                    try:
                        value, kind = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    if kind == winreg.REG_SZ and isinstance(value, str) and Path(value) not in roots:
                        roots.append(Path(value))
        except OSError:
            continue
    return roots


def tool_environment(executable: Path) -> dict[str, str]:
    """Restrict child tool and module searches without changing the execution policy."""
    env = os.environ.copy()
    system = _system_directory()
    env["SystemRoot"] = env["WINDIR"] = str(system.parent)
    env["PATH"] = os.pathsep.join((str(executable.parent), str(system)))
    env["PSModulePath"] = str(system / "WindowsPowerShell" / "v1.0" / "Modules")
    return env
