"""Resolve the live WSL relay for a Windows-only host observation."""
from __future__ import annotations

import errno
import itertools
import os
from pathlib import Path
import re
import shutil
import stat


class WindowsInteropUnavailable(OSError):
    pass


def _relay(path, root, processes, owner):
    match = re.fullmatch(r'([1-9][0-9]{0,9})_interop', path.name)
    if path.parent != root or match is None:
        return False
    try:
        info = path.lstat()
        name = (processes / match[1] / 'comm').read_text(encoding='ascii')
        return (stat.S_ISSOCK(info.st_mode) and info.st_uid == owner
                and re.fullmatch(r'Relay\([1-9][0-9]{0,9}\)\n?', name) is not None)
    except (OSError, UnicodeError):
        return False


def windows_argv(argv, *, environ=None, root=Path('/run/WSL'),
                 processes=Path('/proc'), kernel=None):
    """Choose transport, then execute the original observation exactly once.

    Service jobs have no Windows parent from which to inherit WSL_INTEROP.
    Init sockets are not relay servers. No socket is cached across invocations.
    Missing transport never supplies a capacity or memory observation.
    """
    if os.name == 'nt':
        return list(argv)
    kernel = kernel if kernel is not None else Path('/proc/sys/kernel/osrelease').read_text()
    if not any(word in kernel.lower() for word in ('microsoft', 'wsl')):
        return list(argv)
    environment = os.environ if environ is None else environ
    try:
        info = root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, os.geteuid()}
                or info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise OSError('untrusted interoperability directory')
        ambient = environment.get('WSL_INTEROP', '')
        selected = Path(ambient) if isinstance(ambient, str) and ambient else None
        if selected is None or not _relay(selected, root, processes, info.st_uid):
            entries = list(itertools.islice(root.iterdir(), 129))
            if len(entries) > 128:
                raise OSError('interoperability inventory exceeds bound')
            selected = min((path for path in entries if _relay(path, root, processes, info.st_uid)),
                key=lambda path: int(path.name.partition('_')[0]), default=None)
        if selected is None:
            raise OSError('relay unavailable')
        executable = argv[0] if os.path.isabs(argv[0]) else shutil.which(argv[0])
        if not executable and argv[0] == 'powershell.exe':
            executable = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
        if not executable:
            raise OSError('Windows executable unavailable')
    except (OSError, ValueError, TypeError, IndexError) as exc:
        raise WindowsInteropUnavailable(
            errno.ENOTCONN, 'usable WSL relay is unavailable for Windows probe') from exc
    return ['/usr/bin/env', 'WSL_INTEROP='+str(selected), executable, *argv[1:]]
