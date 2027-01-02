"""Read-back after a 9008 write: pieces, resuming an interrupted read, no rewrite when the USB link is gone (#293),
and the edl_launch guard that turns a read with no data into an error."""
from pathlib import Path
import hashlib
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from tb import edl_launch, flash, layout  # noqa: E402
from tb.sources import SourceError  # noqa: E402

S = layout.SECTOR


class FakeSource:
    """A LUN held in memory. fail_reads: piece numbers (0-based, counted over all read_sectors calls) that fail;
    corrupt_reads: calls whose data comes back with one byte flipped."""

    def __init__(self, size, fail_reads=(), corrupt_reads=()):
        self.disk = bytearray(size)
        self.fail_reads, self.corrupt_reads = set(fail_reads), set(corrupt_reads)
        self.reads, self.writes, self.timeouts = [], 0, []

    def read_sectors(self, lun, start, count, path, timeout=1800):
        self.timeouts.append(timeout)
        call = len(self.reads)
        self.reads.append((start, count))
        if call in self.fail_reads:
            raise SourceError('edl rs 失败（退出码 1）')
        data = bytearray(self.disk[start * S:(start + count) * S])
        if call in self.corrupt_reads:
            data[5] ^= 0xff
        with open(path, 'wb') as f:
            f.write(data)

    def edl(self, cmd, start, path, lun):
        assert cmd == 'ws'
        self.writes += 1
        with open(path, 'rb') as f:
            data = f.read()
        self.disk[start * S:start * S + len(data)] = data


class ReadBack(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.work = self.t.name
        self.img = os.path.join(self.work, 'img.bin')
        self.data = os.urandom(10 * S)
        with open(self.img, 'wb') as f:
            f.write(self.data)
        self.want = hashlib.sha256(self.data).hexdigest()
        p = mock.patch.object(flash, 'READ_PIECE', 3 * S)    # 10 sectors → pieces of 3, 3, 3, 1
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.t.cleanup)

    def run_write(self, src):
        flash.write_verified(src, 0, 0, self.img, len(self.data), self.want, 'super', self.work)

    def leftovers(self):
        return [n for n in os.listdir(self.work) if n.startswith('readback-')]

    def test_reads_in_pieces(self):
        src = FakeSource(len(self.data))
        self.run_write(src)
        self.assertEqual(src.reads, [(0, 3), (3, 3), (6, 3), (9, 1)])
        self.assertEqual(src.writes, 1)
        self.assertEqual(self.leftovers(), [])

    def test_interrupted_read_goes_on_from_failed_piece(self):
        src = FakeSource(len(self.data), fail_reads={2})
        self.run_write(src)
        self.assertEqual(src.reads, [(0, 3), (3, 3), (6, 3), (6, 3), (9, 1)])
        self.assertEqual(src.writes, 1)

    def test_link_gone_stops_without_rewrite(self):
        src = FakeSource(len(self.data), fail_reads={2, 3})
        with self.assertRaises(SourceError) as cm:
            self.run_write(src)
        self.assertEqual(src.writes, 1)                      # no second write into a dead session
        msg = str(cm.exception)
        self.assertIn('已写完', msg)
        self.assertIn(f'前 {6 * S / 2**30:.2f} GiB 读回一致', msg)
        self.assertEqual(self.leftovers(), [])

    def test_interrupted_second_stage_points_to_adopt(self):
        src = FakeSource(len(self.data), fail_reads={2, 3})
        with self.assertRaises(SourceError) as cm:
            flash.write_verified(src, 0, 0, self.img, len(self.data), self.want, 'super', self.work,
                                 rerun=flash.RERUN_AFTER_SETUP)
        self.assertIn('flash --stage adopt', str(cm.exception))
        self.assertNotIn(flash.RERUN_SAME, str(cm.exception))

    def test_interrupted_after_mismatch_does_not_claim_match(self):
        src = FakeSource(len(self.data), corrupt_reads={0}, fail_reads={1, 2})
        with self.assertRaises(SourceError) as cm:
            self.run_write(src)
        msg = str(cm.exception)
        self.assertIn('1 个 1 MiB 块和写入的不同', msg)
        self.assertNotIn('读回一致', msg.split('没核对')[0])
        self.assertEqual(src.writes, 1)

    def test_piece_timeout_is_short(self):
        src = FakeSource(len(self.data))
        self.run_write(src)
        self.assertTrue(all(t == flash.piece_timeout(3 * S) or t == flash.piece_timeout(S) for t in src.timeouts))
        self.assertLess(flash.piece_timeout(1 << 30), 1800)

    def test_mismatch_reads_again_then_rewrites(self):
        src = FakeSource(len(self.data), corrupt_reads={1, 5})   # first pass and second pass each see a bad piece
        self.run_write(src)
        self.assertEqual(src.writes, 2)
        self.assertEqual(len(src.reads), 12)

    def test_mismatch_once_then_second_read_ok(self):
        src = FakeSource(len(self.data), corrupt_reads={0})
        self.run_write(src)
        self.assertEqual(src.writes, 1)
        self.assertEqual(len(src.reads), 8)

    def test_mismatch_report_names_blocks(self):
        src = FakeSource(len(self.data))
        src.disk[:] = self.data
        src.disk[4 * S] ^= 0xff
        st = {}
        diff = flash.read_back(src, 0, 0, len(self.data), self.want, 'super', self.work, self.img, st)
        self.assertEqual(st['error'], 'data')
        self.assertIn('1 个 1 MiB 块不同', diff)


class Guard(unittest.TestCase):
    def test_guarded_read_stops_after_limit(self):
        now = [0.0]
        answers = iter([b'x', b'', b'', b''])
        read = edl_launch.make_guarded_read(lambda *a, **k: next(answers), 60, clock=lambda: now[0])
        self.assertEqual(read(), b'x')
        now[0] = 30
        self.assertEqual(read(), b'')
        now[0] = 59
        self.assertEqual(read(), b'')
        now[0] = 61
        with self.assertRaises(edl_launch.ReadStalled):
            read()

    def test_empty_reads_do_not_wait(self):
        # zero-length packets between payloads come back as b'' at once: no sleeping, or the read crawls (#295)
        now, answers = [0.0], iter([b'', b'x', b''])
        read = edl_launch.make_guarded_read(lambda *a, **k: next(answers), 60, clock=lambda: now[0])
        with mock.patch.object(edl_launch.time, 'sleep', side_effect=AssertionError('slept')):
            now[0] = 0.5
            self.assertEqual(read(), b'')
            self.assertEqual(read(), b'x')
            now[0] = 1.2
            self.assertEqual(read(), b'')

    def test_long_silence_backs_off(self):
        # a dead link: usbread fails at once; after 1 s with nothing, each empty read waits instead of spinning
        now = [0.0]
        read = edl_launch.make_guarded_read(lambda *a, **k: b'', 60, clock=lambda: now[0])
        with mock.patch.object(edl_launch.time, 'sleep') as slept:
            now[0] = 1.5
            self.assertEqual(read(), b'')
        slept.assert_called_once_with(0.2)

    def test_cmd_read_restores_cdc_read(self):
        class Cdc:
            def read(self, *a, **k):
                return b'data'

        class Fh:
            def __init__(self):
                self.cdc = Cdc()

            def cmd_read(self, *a):
                return self.cdc.read()

        fh = Fh()
        wrapped = edl_launch.make_cmd_read(Fh.cmd_read, 60)
        self.assertEqual(wrapped(fh, 0, 0, 1, 'f'), b'data')
        self.assertNotIn('read', vars(fh.cdc))


class EdlTimeout(unittest.TestCase):
    def test_timeout_becomes_source_error(self):
        from tb import sources
        with tempfile.TemporaryDirectory() as t:
            src = sources.EdlSource.__new__(sources.EdlSource)
            src.loader, src.logfile = 'loader.melf', os.path.join(t, 'edl.log')
            boom = sources.subprocess.TimeoutExpired(['edl'], 5, output='partial')
            with mock.patch.object(sources.subprocess, 'run', side_effect=boom):
                with self.assertRaises(SourceError) as cm:
                    src.read_sectors(0, 0, 1, os.path.join(t, 'x.bin'), timeout=5)
            self.assertIn('5 秒没结束', str(cm.exception))
            self.assertIn('partial', open(src.logfile).read())


if __name__ == '__main__':
    unittest.main()
