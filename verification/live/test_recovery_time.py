import unittest
from datetime import datetime, timedelta, timezone

from recovery_time import commits, position_before


class RecoveryTimeTest(unittest.TestCase):
    def test_equal_commit_times_across_rotation_are_indivisible(self):
        cutoff = datetime.fromisoformat('2026-01-02T09:00:00.123456+09:00')
        step = timedelta(microseconds=1)
        events = [(cutoff - step, ('a', 90)), (cutoff, ('a', 220)),
                  (cutoff, ('b', 330)), (cutoff + step, ('b', 500))]
        self.assertEqual(position_before(events, cutoff.astimezone(timezone.utc)), ('a', 90))
        self.assertEqual(position_before(events, cutoff + step), ('b', 330))
        with self.assertRaises(ValueError):
            position_before(events, cutoff, legacy=True)

    def test_legacy_end_event_not_transaction_start(self):
        lines = [b'#260101 23:59:58 server id 1  end_log_pos 80 CRC32 0x1234 Query',
                 b'#260102  0:00:00 server id 1  end_log_pos 210 CRC32 0x4567 Xid = 3',
                 b'#260102  0:00:02 server id 1  end_log_pos 410 CRC32 0x5678 Xid = 4']
        cutoff = datetime.fromisoformat('2026-01-02T00:00:02+00:00')
        self.assertEqual(position_before(commits(lines, 'a', True), cutoff, legacy=True), ('a', 210))

    def test_ambiguous_or_uncovered_times_fail_closed(self):
        cutoff = datetime(2026, 1, 1, tzinfo=timezone.utc)
        before = (cutoff - timedelta(seconds=1), ('a', 100))
        after = (cutoff, ('a', 200))
        for events in ([before], [after], [before, after, (before[0], ('a', 300))]):
            with self.assertRaises(ValueError):
                position_before(events, cutoff)
        with self.assertRaises(ValueError):
            position_before([before, after], cutoff.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            list(commits([b'# immediate_commit_timestamp=1767225600000000 (UTC)'], 'a', False))


if __name__ == '__main__':
    unittest.main()
