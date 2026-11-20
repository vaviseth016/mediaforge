"""Update or create the 'MediaForge Dev' desktop shortcut."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def update_shortcut() -> Path | None:
    desktop = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
    if not desktop.exists():
        return None
    shortcut_path = desktop / "MediaForge Dev.lnk"
    project_dir = Path(__file__).resolve().parent.parent
    pythonw = project_dir / ".venv" / "Scripts" / "pythonw.exe"
    icon = project_dir / "src" / "mediaforge" / "resources" / "mediaforge.ico"

    ps_code = f"""
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut('{shortcut_path}')
    $sc.TargetPath = '{pythonw}'
    $sc.Arguments = '-m mediaforge'
    $sc.WorkingDirectory = '{project_dir}'
    $sc.IconLocation = '{icon},0'
    $sc.Description = 'MediaForge Universal Downloader (Development Mode)'
    $sc.Save()
    """
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_code], check=True)
    return shortcut_path


if __name__ == "__main__":
    path = update_shortcut()
    if path:
        print(f"MediaForge Dev shortcut successfully verified/updated at: {path}")
    else:
        print("Desktop directory could not be located.")
