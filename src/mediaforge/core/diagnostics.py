"""Safe, read-only environment and external-tool diagnostics."""

from __future__ import annotations

import ctypes
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast


@dataclass(frozen=True, slots=True)
class ToolDiagnostic:
    """Availability and version information for one external tool."""

    name: str
    available: bool
    path: str | None = None
    version: str | None = None
    error: str | None = None
    command: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": self.available,
            "path": self.path,
            "version": self.version,
            "error": self.error,
            "command": list(self.command),
        }


@dataclass(frozen=True, slots=True)
class EnvironmentDiagnostics:
    """JSON-safe snapshot of the local runtime without credential values."""

    operating_system: str
    os_version: str
    architecture: str
    cpu: str
    cpu_count: int | None
    ram_total_bytes: int | None
    disk_total_bytes: int
    disk_free_bytes: int
    gpu: tuple[str, ...]
    shell: str
    current_working_directory: str
    python_version: str
    python_executable: str
    python_installations: tuple[ToolDiagnostic, ...]
    virtual_environment: str | None
    path_entries: tuple[str, ...]
    write_permission: bool
    tools: dict[str, ToolDiagnostic] = field(default_factory=dict)
    package_managers: tuple[str, ...] = ()
    network_available: bool | None = None
    network_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "operating_system": self.operating_system,
            "os_version": self.os_version,
            "architecture": self.architecture,
            "cpu": self.cpu,
            "cpu_count": self.cpu_count,
            "ram_total_bytes": self.ram_total_bytes,
            "disk_total_bytes": self.disk_total_bytes,
            "disk_free_bytes": self.disk_free_bytes,
            "gpu": list(self.gpu),
            "shell": self.shell,
            "current_working_directory": self.current_working_directory,
            "python_version": self.python_version,
            "python_executable": self.python_executable,
            "python_installations": [item.to_dict() for item in self.python_installations],
            "virtual_environment": self.virtual_environment,
            "path_entries": list(self.path_entries),
            "write_permission": self.write_permission,
            "tools": {name: item.to_dict() for name, item in self.tools.items()},
            "package_managers": list(self.package_managers),
            "network_available": self.network_available,
            "network_error": self.network_error,
        }


_DEFAULT_PROBES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "git": (("git",), ("--version",)),
    "yt-dlp": (("yt-dlp", "yt-dlp.exe"), ("--version",)),
    "gallery-dl": (("gallery-dl", "gallery-dl.exe"), ("--version",)),
    "playwright": (("playwright", "playwright.exe"), ("--version",)),
    "ffmpeg": (("ffmpeg", "ffmpeg.exe"), ("-version",)),
    "ffprobe": (("ffprobe", "ffprobe.exe"), ("-version",)),
    "aria2c": (("aria2c", "aria2c.exe"), ("--version",)),
    "node": (("node", "node.exe"), ("--version",)),
    "pip": (("pip", "pip3"), ("--version",)),
    "uv": (("uv", "uv.exe"), ("--version",)),
    "winget": (("winget", "winget.exe"), ("--version",)),
    "choco": (("choco", "choco.exe"), ("--version",)),
    "brew": (("brew",), ("--version",)),
    "apt": (("apt", "apt-get"), ("--version",)),
}


def detect_tool(
    name: str,
    candidates: Sequence[str] | None = None,
    version_arguments: Sequence[str] = ("--version",),
    *,
    override: str | os.PathLike[str] | None = None,
    timeout_seconds: float = 5.0,
) -> ToolDiagnostic:
    """Locate and safely execute one bounded version command (never a shell)."""

    executable: str | None = None
    if override:
        override_path = Path(override).expanduser()
        executable = (
            str(override_path.resolve()) if override_path.is_file() else shutil.which(str(override))
        )

    def _find_bundled() -> str | None:
        exe_dir = Path(sys.executable).resolve().parent
        tool_dirs = [exe_dir / "tools", exe_dir, exe_dir / "_internal" / "tools"]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            tool_dirs.extend([Path(meipass) / "tools", Path(meipass)])
        if not getattr(sys, "frozen", False):
            tool_dirs.append(Path(__file__).resolve().parents[3] / "packaging" / "tools")
        for candidate in candidates or (name,):
            for tdir in tool_dirs:
                cand_path = tdir / candidate
                if cand_path.is_file():
                    return str(cand_path.resolve())
        return None

    # When installed/frozen, prefer MediaForge's own tested bundled tools (ffmpeg 9.x full, ffprobe,
    # aria2c, node) over potentially stale external tools on the system PATH unless overridden in Settings.
    if executable is None and getattr(sys, "frozen", False):
        executable = _find_bundled()

    if executable is None:
        for candidate in candidates or (name,):
            if resolved := shutil.which(candidate):
                executable = resolved
                break
    if executable is None:
        executable = _find_bundled()
    if executable is None:
        return ToolDiagnostic(name=name, available=False, error="Not found on PATH")

    exe_lower = executable.casefold()
    if os.name == "nt":
        # Avoid Windows Store AppExecLink and Chocolatey shimgen wrappers that spawn grandchild consoles
        if (
            "windowsapps" in exe_lower
            or "chocolatey\\bin" in exe_lower
            or name in {"winget", "choco", "uv", "brew", "apt"}
        ):
            return ToolDiagnostic(
                name=name,
                available=True,
                path=executable,
                version="Detected on PATH",
                command=(executable, *version_arguments),
            )
        # Resolve Git's cmd\git.exe wrapper directly to mingw64\bin\git.exe to avoid grandchild console flash
        if name == "git" and "\\git\\cmd\\git.exe" in exe_lower:
            mingw_git = Path(executable).resolve().parent.parent / "mingw64" / "bin" / "git.exe"
            if mingw_git.is_file():
                executable = str(mingw_git)

    command = (executable, *version_arguments)
    return _run_version_command(name, command, timeout_seconds=timeout_seconds)


_IN_PROCESS_PYTHON_PACKAGES: dict[str, str] = {
    "yt-dlp": "yt_dlp",
    "gallery-dl": "gallery_dl",
    "playwright": "playwright",
    "pip": "pip",
}


def collect_environment_diagnostics(
    *,
    working_directory: str | os.PathLike[str] | None = None,
    tool_overrides: Mapping[str, str | os.PathLike[str]] | None = None,
    check_network: bool = False,
    network_url: str = "https://www.python.org/",
) -> EnvironmentDiagnostics:
    """Collect a bounded read-only diagnostic snapshot.

    Network access is disabled by default and, when explicitly requested, is a
    three-second HTTPS HEAD request. No environment values other than sanitized
    PATH locations are included.
    """

    cwd = Path(working_directory or Path.cwd()).resolve()
    disk = shutil.disk_usage(cwd)
    overrides = dict(tool_overrides or {})
    tools: dict[str, ToolDiagnostic] = {}
    for name, (candidates, arguments) in _DEFAULT_PROBES.items():
        if name in _IN_PROCESS_PYTHON_PACKAGES and not overrides.get(name):
            pkg_diag = _detect_current_python_package(name, _IN_PROCESS_PYTHON_PACKAGES[name])
            if pkg_diag.available:
                tools[name] = pkg_diag
                continue
        tools[name] = detect_tool(
            name,
            candidates,
            arguments,
            override=overrides.get(name),
        )
        if not tools[name].available and name in _IN_PROCESS_PYTHON_PACKAGES:
            tools[name] = _detect_current_python_package(name, _IN_PROCESS_PYTHON_PACKAGES[name])

    python_installations = _detect_python_installations()
    package_managers = tuple(
        name for name in ("pip", "uv", "winget", "choco", "brew", "apt") if tools[name].available
    )
    network_available: bool | None = None
    network_error: str | None = None
    if check_network:
        network_available, network_error = _check_network(network_url)

    return EnvironmentDiagnostics(
        operating_system=platform.system() or os.name,
        os_version=platform.platform(aliased=True, terse=False),
        architecture=platform.machine() or platform.architecture()[0],
        cpu=platform.processor() or platform.uname().processor or "Unknown",
        cpu_count=os.cpu_count(),
        ram_total_bytes=_total_memory_bytes(),
        disk_total_bytes=disk.total,
        disk_free_bytes=disk.free,
        gpu=_detect_gpus(),
        shell=_detect_shell(),
        current_working_directory=str(cwd),
        python_version=platform.python_version(),
        python_executable=sys.executable,
        python_installations=python_installations,
        virtual_environment=_virtual_environment(),
        path_entries=_sanitized_path_entries(),
        write_permission=os.access(cwd, os.W_OK),
        tools=tools,
        package_managers=package_managers,
        network_available=network_available,
        network_error=network_error,
    )


def format_environment_report(diagnostics: EnvironmentDiagnostics) -> str:
    """Render a concise text report suitable for first-run display or copy."""

    gib = 1024**3
    ram = (
        f"{diagnostics.ram_total_bytes / gib:.1f} GiB"
        if diagnostics.ram_total_bytes is not None
        else "Unknown"
    )
    tool_lines = []
    for name in ("git", "yt-dlp", "gallery-dl", "playwright", "ffmpeg", "ffprobe", "aria2c", "node"):
        tool = diagnostics.tools.get(name)
        description = tool.version if tool and tool.available else "Not found"
        tool_lines.append(f"{name}: {description}")
    return "\n".join(
        [
            "MEDIAFORGE — SYSTEM ANALYSIS",
            "",
            f"Operating System: {diagnostics.operating_system} ({diagnostics.os_version})",
            f"Architecture: {diagnostics.architecture}",
            f"CPU: {diagnostics.cpu} ({diagnostics.cpu_count or 'unknown'} logical cores)",
            f"RAM: {ram}",
            f"Available Disk: {diagnostics.disk_free_bytes / gib:.1f} GiB",
            f"Python: {diagnostics.python_version} ({diagnostics.python_executable})",
            *tool_lines,
            f"Project Directory: {diagnostics.current_working_directory}",
            f"Permissions: {'Writable' if diagnostics.write_permission else 'Read-only'}",
        ]
    )


def _run_version_command(
    name: str, command: Sequence[str], *, timeout_seconds: float
) -> ToolDiagnostic:
    try:
        completed = subprocess.run(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
            shell=False,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return ToolDiagnostic(
            name=name,
            available=False,
            path=command[0] if command else None,
            error=_bounded(str(exc)),
            command=tuple(command),
        )
    output = (completed.stdout or "").strip()
    first_line = next((line.strip() for line in output.splitlines() if line.strip()), None)
    if completed.returncode != 0:
        return ToolDiagnostic(
            name=name,
            available=False,
            path=command[0],
            version=first_line,
            error=f"Version command exited with status {completed.returncode}: {_bounded(output)}",
            command=tuple(command),
        )
    return ToolDiagnostic(
        name=name,
        available=True,
        path=command[0],
        version=_bounded(first_line or "Version unavailable"),
        command=tuple(command),
    )


def _detect_current_python_package(distribution: str, module: str) -> ToolDiagnostic:
    try:
        version = importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return ToolDiagnostic(name=distribution, available=False, error="Not installed")
    command = (sys.executable, "-m", module, "--version")
    return ToolDiagnostic(
        name=distribution,
        available=True,
        path=sys.executable,
        version=_bounded(version),
        command=command,
    )


def _detect_python_installations() -> tuple[ToolDiagnostic, ...]:
    seen: set[str] = set()
    results: list[ToolDiagnostic] = []
    if sys.executable:
        norm_self = os.path.normcase(os.path.abspath(sys.executable))
        seen.add(norm_self)
        results.append(
            ToolDiagnostic(
                name="python",
                available=True,
                path=sys.executable,
                version=f"Python {platform.python_version()}",
                command=(sys.executable, "--version"),
            )
        )
    return tuple(results)


def _detect_gpus() -> tuple[str, ...]:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return ()
    try:
        completed = subprocess.run(
            [executable, "--query-gpu=name", "--format=csv,noheader"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.0,
            check=False,
            shell=False,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if completed.returncode != 0:
        return ()
    return tuple(
        _bounded(line.strip(), 200) for line in completed.stdout.splitlines() if line.strip()
    )


def _check_network(url: str) -> tuple[bool, str | None]:
    try:
        request = urllib.request.Request(
            url, method="HEAD", headers={"User-Agent": "MediaForge-Diagnostics"}
        )
        with urllib.request.urlopen(request, timeout=3.0) as response:
            return response.status < 500, None
    except (OSError, ValueError) as exc:
        return False, _bounded(str(exc))


def _total_memory_bytes() -> int | None:
    if os.name == "nt":

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_physical", ctypes.c_ulonglong),
                ("available_physical", ctypes.c_ulonglong),
                ("total_page_file", ctypes.c_ulonglong),
                ("available_page_file", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended_virtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        try:
            windll = cast(Any, ctypes).windll
            if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.total_physical)
        except (AttributeError, OSError):
            return None
    try:
        sysconf = cast(Any, os).sysconf
        pages = sysconf("SC_PHYS_PAGES")
        page_size = sysconf("SC_PAGE_SIZE")
        return int(pages * page_size)
    except (AttributeError, OSError, ValueError):
        return None


def _detect_shell() -> str:
    if value := os.environ.get("SHELL"):
        return value
    if os.environ.get("PSMODULEPATH"):
        return "PowerShell"
    return os.environ.get("COMSPEC", "Unknown")


def _virtual_environment() -> str | None:
    if value := os.environ.get("VIRTUAL_ENV"):
        return str(Path(value))
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return sys.prefix
    return None


def _sanitized_path_entries() -> tuple[str, ...]:
    home = str(Path.home())
    entries: list[str] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        entries.append(entry.replace(home, "~", 1) if entry.startswith(home) else entry)
    return tuple(entries)


def _creation_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0


def _bounded(value: str, maximum: int = 500) -> str:
    compact = value.strip()
    return compact if len(compact) <= maximum else compact[: maximum - 1] + "…"


__all__ = [
    "EnvironmentDiagnostics",
    "ToolDiagnostic",
    "collect_environment_diagnostics",
    "detect_tool",
    "format_environment_report",
]
