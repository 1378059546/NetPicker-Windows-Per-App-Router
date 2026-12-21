# -*- coding: utf-8 -*-
"""Windows shortcut resolution helpers used by the WFP backend.

The legacy ForceBindIP/proxy launcher has been removed; only
``resolve_shortcut`` remains because rule loading and installed-app scanning
resolve ``.lnk`` files to real ``.exe`` targets.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def _split_args(args_str: str) -> list:
    if not args_str or not args_str.strip():
        return []
    try:
        return shlex.split(args_str)
    except ValueError:
        return args_str.split()


def resolve_shortcut(lnk_path) -> tuple:
    """Resolve a ``.lnk`` shortcut to ``(target_exe, args, workdir)``.

    Tries pywin32 COM first and falls back to a PowerShell one-liner.
    """
    lnk = Path(lnk_path)
    exe, args_str, workdir = "", "", ""
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortCut(str(lnk))
        exe = shortcut.Targetpath or ""
        args_str = shortcut.Arguments or ""
        workdir = shortcut.WorkingDirectory or ""
    except Exception:
        ps_path = str(lnk).replace("'", "''")
        cmd = (
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{ps_path}');"
            "Write-Output $s.TargetPath; Write-Output $s.Arguments;"
            "Write-Output $s.WorkingDirectory"
        )
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=8,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            lines = [line.strip() for line in out.stdout.splitlines() if line.strip()]
            if len(lines) >= 1:
                exe = lines[0]
            if len(lines) >= 2:
                args_str = lines[1]
            if len(lines) >= 3:
                workdir = lines[2]
        except Exception:
            pass
    fallback_dir = str(Path(exe).parent) if exe else str(lnk.parent)
    return exe, _split_args(args_str), workdir or fallback_dir
