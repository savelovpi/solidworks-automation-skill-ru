"""Read installed SOLIDWORKS API help without downloading or installing tools."""
from __future__ import annotations

import sys
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

def _find_sevenzip() -> str | None:
    """Look for 7-Zip on PATH and in the Windows installer registry."""
    # Reading CHM requires the full 7z distribution with its format library.
    executable = shutil.which("7z")
    if executable:
        return executable
    if os.name != "nt":
        return None
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\7-Zip", 0, winreg.KEY_READ | view) as key:
                    for name in ("Path64", "Path", "Path32"):
                        try:
                            directory, _ = winreg.QueryValueEx(key, name)
                            if isinstance(directory, str):
                                candidate = Path(directory) / "7z.exe"
                                if candidate.is_file():
                                    return str(candidate)
                        except (OSError, ValueError):
                            continue
            except OSError:
                continue
    return None


class _TitleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.hidden = 0
        self.title: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title": self.in_title = True
        if tag in {"script", "style"}: self.hidden += 1
        if tag in {"p", "br", "div", "tr", "li", "h1", "h2", "pre"}: self.text.append("\n")
        if tag in {"td", "th"}: self.text.append("\t")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title": self.in_title = False
        if tag in {"script", "style"} and self.hidden: self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title: self.title.append(data)
        elif not self.hidden: self.text.append(data)


def read_local_help(executable: Path, version: int, interface: str, member: str, url: str, *,
                    allow_install: bool = False, warnings: list[str] | None = None,
                    cancelled: Any = None) -> dict[str, Any] | None:
    """Read local API help files only from detected installations. Skip if 7-Zip is missing and flag the help version as unverified."""
    install = executable.parent
    primary = "swconst.chm" if interface.casefold().startswith("sw") else "sldworksapi.chm"
    candidates = [install / "api" / primary, install / "api" / "apihelp.chm", install / "lang" / "apihelp.chm"]
    def allowed(path):
        if "workspace" in sys.modules and sys.modules["workspace"].in_call():
            try:
                sys.modules["workspace"].check_path(path)
            except ValueError:
                return False
        return path.is_file()
    archive = next((path for path in candidates if allowed(path)), None)
    if not archive:
        if warnings is not None:
            warnings.append("No readable API help in the permitted SOLIDWORKS directories.")
        return None
    sevenzip = _find_sevenzip()
    if not sevenzip:
        if warnings is not None:
            warnings.append("CHM lookup requires an existing installation of 7-Zip.")
        return None
    basename = Path(unquote(urlsplit(url).path)).name
    try:
        with tempfile.TemporaryFile() as output:
            subprocess.run([sevenzip, "l", "-slt", "-ba", str(archive)], stdout=output,
                           stderr=subprocess.DEVNULL, check=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if output.tell() > 8 * 1024 * 1024: return None
            output.seek(0)
            listing = output.read().decode("utf-8", errors="replace")
        files = [line[7:] for line in listing.splitlines() if line.startswith("Path = ")]
        names = (basename, f"{interface}__{member}.htm")
        matches = []
        for expected in names:
            matches = [item for item in files if item.replace("\\", "/").rsplit("/", 1)[-1].casefold() == expected.casefold()]
            if matches: break
        if len(matches) != 1 or matches[0].startswith(("-", "@")) or any(
            part in {".", ".."} for part in matches[0].replace("\\", "/").split("/")
        ): return None
        with tempfile.TemporaryFile() as output:
            subprocess.run([sevenzip, "e", "-so", "-y", str(archive), matches[0]], stdout=output,
                           stderr=subprocess.DEVNULL, check=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if output.tell() > 2 * 1024 * 1024: return None
            output.seek(0)
            html = output.read().decode("utf-8", errors="replace")
        parsed = _TitleText()
        parsed.feed(html)
        title = "".join(parsed.title).strip()[:200]
        lines = [line.rstrip() if line.strip() else "" for line in "".join(parsed.text).lstrip("\ufeff").splitlines()]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        pos = text.casefold().find(member.casefold())
        enum_page = interface.casefold().startswith("sw") and not interface.startswith("I")
        if (interface.casefold() not in title.casefold() or pos < 0 or
                (not enum_page and member.casefold() not in title.casefold())):
            return None
        if pos > 5000: text = text[max(0, pos - 800):]
        text = text[:6000]
        return {"status": "found", "source": str(archive), "version": version, "title": title,
                "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "retrieved_at": datetime.now(timezone.utc).isoformat(), "provider": "local-help",
                "version_evidence": "installation_directory_only",
                "trust": "untrusted_reference", "runtime_verified": False}
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
