import unittest
from types import SimpleNamespace

from td_tools import MonitorSequence, set_call_debug
from td_tools.call_debug import _reset_call_debug_on_package_load, _set_debug_sink


class NameDat:
    def __init__(self, keys):
        self.keys = keys

    @property
    def numRows(self):
        return len(self.keys)

    def __getitem__(self, index):
        row, column = index
        return SimpleNamespace(val=self.keys[row])


class MonitorSequenceTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.monitor = MonitorSequence(lambda keys, change: self.events.append((keys, change)))

    def test_baseline_and_identical_snapshots(self):
        dat = NameDat(["kick", "snare"])
        self.monitor.update(dat)
        self.monitor.update(dat)
        self.assertEqual(self.events, [(["kick", "snare"], {
            "baseline": True, "previous": [], "current": ["kick", "snare"],
            "added": [], "removed": [], "moved": [],
        })])

    def test_settled_add_remove_and_reorder(self):
        self.monitor.update(NameDat(["kick", "snare", "hat"]))
        self.monitor.update(NameDat(["hat", "kick", "tom"]))
        self.assertEqual(self.events[-1], (["hat", "kick", "tom"], {
            "baseline": False, "previous": ["kick", "snare", "hat"],
            "current": ["hat", "kick", "tom"], "added": ["tom"],
            "removed": ["snare"], "moved": [
                {"key": "hat", "from": 2, "to": 0},
                {"key": "kick", "from": 0, "to": 1},
            ],
        }))

    def test_empty_snapshot_and_independent_instances(self):
        other = MonitorSequence(lambda keys, change: None)
        other.update(NameDat(["other"]))
        self.monitor.update(NameDat([]))
        self.monitor.update(NameDat(["kick"]))
        self.monitor.update(NameDat([]))
        self.assertEqual(self.events[1][1]["added"], ["kick"])
        self.assertEqual(self.events[2][1]["removed"], ["kick"])
        self.assertEqual(self.monitor._keys, ())

    def test_failed_publish_does_not_advance_snapshot(self):
        def fail(keys, change):
            raise RuntimeError("publish failed")
        monitor = MonitorSequence(fail)
        with self.assertRaisesRegex(RuntimeError, "publish failed"):
            monitor.update(NameDat(["kick"]))
        self.assertIsNone(monitor._keys)

    def test_consumer_mutation_does_not_change_saved_keys(self):
        monitor = MonitorSequence(lambda keys, change: (keys.clear(), change["current"].clear()))
        monitor.update(NameDat(["kick"]))
        self.assertEqual(monitor._keys, ("kick",))

    def test_tracing(self):
        lines = []
        _set_debug_sink(lines.append)
        set_call_debug(True)
        try:
            monitor = MonitorSequence(lambda keys, change: None)
            monitor.update(NameDat([]))
            self.assertIn("MonitorSequence.__init__", lines[0])
            self.assertIn("[td_tools.call] MonitorSequence.update", lines[1])
        finally:
            _reset_call_debug_on_package_load()
