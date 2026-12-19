"""Read installed SOLIDWORKS API help without downloading or installing tools."""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

if __package__:
    from . import trusted_windows_tools as tools
else:
    import trusted_windows_tools as tools


def _find_sevenzip() -> str | None:
    """Require the executable and CHM format library in a machine-wide 7-Zip install."""
    for root in tools.program_files_directories():
        directory = root / "7-Zip"
        try:
            executable = tools.trusted_file(directory / "7z.exe")
            tools.trusted_file(directory / "7z.dll")
        except (OSError, ValueError):
            continue
        return str(executable)
    return None


def _read_7z(executable: str, arguments: list[str], limit: int) -> str:
    """Keep 7-Zip out of the project directory and away from the MCP stdin stream."""
    binary = Path(executable)
    with tempfile.TemporaryFile() as output:
        subprocess.run(
            [executable, *arguments], cwd=str(binary.parent), env=tools.tool_environment(binary),
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, shell=False,
            check=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if output.tell() > limit:
            raise ValueError("Help data exceeds the local lookup size limit.")
        output.seek(0)
        return output.read().decode("utf-8", errors="replace")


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

    def allowed(path: Path) -> bool:
        try:
            if "workspace" in sys.modules and sys.modules["workspace"].in_call():
                sys.modules["workspace"].check_library(path)
            tools.trusted_file(path)
            return True
        except (OSError, ValueError):
            return False

    archive = next((path for path in candidates if allowed(path)), None)
    if not archive:
        if warnings is not None:
            warnings.append("No readable API help in the permitted SOLIDWORKS directories.")
        return None
    try:
        sevenzip = _find_sevenzip()
        if not sevenzip:
            if warnings is not None:
                warnings.append("CHM lookup requires a trusted machine-wide 7-Zip installation.")
            return None
        basename = Path(unquote(urlsplit(url).path)).name
        listing = _read_7z(sevenzip, ["l", "-slt", "-ba", str(archive)], 8 * 1024 * 1024)
        files = [line[7:] for line in listing.splitlines() if line.startswith("Path = ")]
        names = (basename, f"{interface}__{member}.htm")
        matches = []
        for expected in names:
            matches = [item for item in files if item.replace("\\", "/").rsplit("/", 1)[-1].casefold() == expected.casefold()]
            if matches: break
        if len(matches) != 1 or matches[0].startswith(("-", "@")) or any(
            part in {".", ".."} for part in matches[0].replace("\\", "/").split("/")
        ): return None
        html = _read_7z(sevenzip, ["e", "-so", "-y", "-spd", str(archive), matches[0]], 2 * 1024 * 1024)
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
        if warnings is not None:
            warnings.append("Local CHM lookup failed or was blocked. Continuing with type libraries.")
        return None
