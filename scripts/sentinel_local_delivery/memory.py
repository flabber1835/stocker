"""Read whole-host headroom before additional local delivery work; no reclamation."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

from .windows_interop import windows_argv

from .model import DeliveryRefused

RESERVE_BYTES = 1024**3
WINDOWS_COMMAND = (
    "$ErrorActionPreference='Stop';"
    "$s=Get-CimInstance Win32_OperatingSystem;"
    "$m=Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory;"
    "@{available_bytes=[long]$s.FreePhysicalMemory*1024;"
    "total_bytes=[long]$s.TotalVisibleMemorySize*1024;"
    "paged_pool_bytes=[long]$m.PoolPagedBytes;"
    "nonpaged_pool_bytes=[long]$m.PoolNonpagedBytes}|ConvertTo-Json -Compress"
)


_RUN_VALUE_OPTIONS = frozenset({
    '--memory', '-m', '--memory-swap', '--memory-reservation', '--cpus',
    '--pids-limit', '--network', '--user', '-u', '--mount', '--volume', '-v',
    '--env', '-e', '--env-file', '--name', '--label', '-l', '--entrypoint',
    '--pull', '--platform', '--cap-drop', '--cap-add', '--security-opt',
    '--workdir', '-w', '--restart', '--hostname', '--cidfile', '--ulimit',
    '--stop-timeout', '--device', '--tmpfs',
})
_RUN_FLAGS = frozenset({
    '--rm', '--read-only', '--init', '--interactive', '-i', '--tty', '-t',
    '--detach', '-d',
})


def container_budget(argv):
    """Read only Docker options, before IMAGE and its independent command."""
    if list(argv[:2]) != ['docker', 'run']:
        raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
    values, i = [], 2
    while i < len(argv):
        arg = argv[i]
        if arg == '--':
            if i+1 >= len(argv):
                raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
            break
        if not arg.startswith('-'):
            break  # IMAGE ends Docker options.
        name, equal, value = arg.partition('=')
        if name in _RUN_VALUE_OPTIONS:
            if not equal:
                i += 1
                if i >= len(argv):
                    raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
                value = argv[i]
            if name in {'--memory', '-m'}:
                values.append(value)
        elif name not in _RUN_FLAGS or equal and not name.startswith('--'):
            raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
        i += 1
    else:
        raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
    if len(values) != 1 or not re.fullmatch(r'[1-9][0-9]*[bkmg]?', values[0], re.I):
        raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
    text = values[0].lower()
    unit = {'b':1, 'k':1024, 'm':1024**2, 'g':1024**3}
    return int(text[:-1])*unit[text[-1]] if text[-1] in unit else int(text)


def observe(*, read_text=None, run=None):
    read = read_text or (lambda name: Path(name).read_text())
    execute = run or subprocess.run
    try:
        info = read('/proc/meminfo')
        found = re.findall(r'^MemAvailable:\s+([0-9]+) kB$', info, re.M)
        if len(info) > 65536 or len(found) != 1:
            raise ValueError('guest counter malformed')
        result = {'linux_available_bytes':int(found[0])*1024, 'windows':None}
        release = read('/proc/sys/kernel/osrelease').lower()
        if 'microsoft' in release or 'wsl' in release:
            child = execute(windows_argv(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', WINDOWS_COMMAND]),
                            capture_output=True, timeout=5, check=True)
            if len(child.stdout) > 8192:
                raise ValueError('host counters exceed bound')
            value = json.loads(child.stdout)
            if (not isinstance(value, dict) or set(value) != {'available_bytes', 'total_bytes',
                    'paged_pool_bytes', 'nonpaged_pool_bytes'}
                    or any(type(v) is not int or v < 0 for v in value.values())
                    or not 0 < value['available_bytes'] <= value['total_bytes']):
                raise ValueError('host counters malformed')
            result['windows'] = value
        return result
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise DeliveryRefused('ADDITIONAL_WORK_HOST_MEMORY_UNMEASURED') from exc


def require_headroom(budget, evidence):
    if type(budget) is not int or budget <= 0:
        raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
    required = budget + RESERVE_BYTES
    if evidence['linux_available_bytes'] < required:
        raise DeliveryRefused('ADDITIONAL_WORK_LINUX_MEMORY_PRESSURE')
    if evidence['windows'] is not None and evidence['windows']['available_bytes'] < required:
        raise DeliveryRefused('ADDITIONAL_WORK_WINDOWS_MEMORY_PRESSURE')


def admit_compose(limits, service, output):
    """One fresh admission for an explicitly selected, bounded Compose service."""
    from .model import atomic_json, utcnow
    selected = limits.get(service) if isinstance(limits,dict) else None
    budget = selected.get('mem_limit') if isinstance(selected,dict) else None
    if type(budget) is not int or budget <= 0:
        raise DeliveryRefused('ADDITIONAL_WORK_MEMORY_BOUND_REQUIRED')
    value = dict(schema='sentinel.host-memory-admission/1', observed_at=utcnow().isoformat(),
        service=service, budget_bytes=budget, reserve_bytes=RESERVE_BYTES, observed=observe())
    atomic_json(output,value)
    require_headroom(budget,value['observed'])
    return value


def measurement_basis(report, admission):
    """Admission is a point observation, not continuous Windows measurement."""
    if admission['observed']['windows'] is not None:
        report['linux_guest_min_mem_available_bytes'] = report['host_min_mem_available_bytes']
        for name in ('host_mem_total_bytes','host_min_mem_available_basis_points'):
            if name in report:
                report['linux_guest_'+name[len('host_'):]] = report.pop(name)
        report['host_min_mem_available_bytes'] = None
        report['host_memory_verdict'] = 'UNMEASURED_WINDOWS'
    report['memory_admission'] = admission
    return report


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limits-json', required=True)
    parser.add_argument('--service', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        admit_compose(json.loads(args.limits_json),args.service,args.output)
    except DeliveryRefused as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == '__main__':
    main()
