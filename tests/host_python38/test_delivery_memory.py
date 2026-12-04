"""Whole-host admission and guest reporting retain minimum NAS host support."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.sentinel_local_delivery import memory


class DeliveryMemoryCompatibility(unittest.TestCase):
    def test_windows_probe_and_guest_reporting_do_not_borrow_host_headroom(self):
        windows = dict(available_bytes=2**30,total_bytes=2**34,paged_pool_bytes=1,nonpaged_pool_bytes=1)
        def read(path):
            return 'MemAvailable: 8388608 kB\n' if path.endswith('meminfo') else 'microsoft-standard-WSL2'
        with patch.object(memory, 'windows_argv', list):
            actual = memory.observe(read_text=read,run=lambda *a,**kw:SimpleNamespace(stdout=json.dumps(windows).encode()))
        self.assertEqual(actual['linux_available_bytes'],2**33)
        self.assertEqual(actual['windows'],windows)
        with self.assertRaisesRegex(memory.DeliveryRefused,'WINDOWS_MEMORY_PRESSURE'):
            memory.require_headroom(384*1024**2,actual)
        report = dict(host_min_mem_available_bytes=2**33,host_mem_total_bytes=2**34,
                      host_min_mem_available_basis_points=5000,host_memory_verdict='OBSERVED')
        memory.measurement_basis(report,dict(observed=actual))
        self.assertIsNone(report['host_min_mem_available_bytes'])
        self.assertEqual(report['linux_guest_mem_total_bytes'],2**34)
        self.assertEqual(report['host_memory_verdict'],'UNMEASURED_WINDOWS')
