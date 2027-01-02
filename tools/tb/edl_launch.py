"""Run bkerler/edl with a longer wait for the loader's answer after a data transfer (#82).

Started by sources.EdlSource with edl's own Python interpreter: `<python> edl_launch.py <edl arguments>`.
Standard library plus the edlclient installed next to that interpreter; nothing in edl is changed on disk.

edl's firehose.wait_for_data() gives up after four empty reads (about 4.4 s in all). When the USB path
adds latency, the loader's ACK for a large write can arrive later than that and edl reports `Error:{}`. Here edl stops waiting only
after TB_EDL_ACK_TIMEOUT seconds (default 60) in a row without any data; an answer that arrives quickly is
returned exactly as before. If edlclient does not look as expected, edl runs unchanged.

edl's firehose.cmd_read() loops `while bytestoread > 0` on cdc.read(); when the device stops sending (USB
gone: usbread returns b'' at once on a pipe error) that loop never ends and edl sits at 100 % CPU until the
caller's 30-minute timeout (#293). During cmd_read the same TB_EDL_ACK_TIMEOUT applies: that long in a row
without any data and edl stops with an error, so the caller can react.
"""
import math, os, sys, time

DEFAULT_ACK_TIMEOUT = 60.0


def ack_timeout():
    try:
        value = float(os.environ.get('TB_EDL_ACK_TIMEOUT', DEFAULT_ACK_TIMEOUT))
    except ValueError:
        return DEFAULT_ACK_TIMEOUT
    return value if math.isfinite(value) and value > 0 else DEFAULT_ACK_TIMEOUT    # inf / nan would never time out


def make_wait_for_data(limit, clock=time.monotonic, sleep=time.sleep):
    """firehose.wait_for_data with the four-empty-reads limit replaced by `limit` seconds without data."""
    def wait_for_data(self):
        tmp = bytearray()
        last = clock()
        while b'response value' not in tmp:
            res = self.cdc.read(timeout=None)
            if res == b'':
                if clock() - last >= limit:
                    break
                sleep(0.1)
                continue
            last = clock()
            tmp += res
        return tmp
    return wait_for_data


class ReadStalled(Exception):
    pass


def make_guarded_read(read, limit, clock=time.monotonic, quiet=1.0):
    """cdc.read that raises ReadStalled after `limit` seconds in a row of empty reads.

    An empty read is normal while data flows (usbread returns b'' at once for a zero-length packet, which ends a
    transfer of a whole number of packets): it must not wait, or the read drops to a few MB/s and the device gives
    up with an I/O error (a 0.2 s wait on every empty read did exactly that, #295). Data follows such a packet within
    milliseconds, so only after `quiet` seconds with nothing does each empty read wait a little: on a dead link
    usbread fails at once and prints a line each time, and the wait keeps that to a few lines a second instead of a
    busy loop filling the log until `limit`."""
    last = [clock()]

    def guarded(*args, **kwargs):
        data = read(*args, **kwargs)
        if data:
            last[0] = clock()
            return data
        idle = clock() - last[0]
        if idle >= limit:
            raise ReadStalled(f'edl_launch: no data from the device for {limit:.0f} s while reading (USB gone?)')
        if idle >= quiet:
            time.sleep(0.2)
        return data
    return guarded


def make_cmd_read(orig, limit, clock=time.monotonic):
    """firehose.cmd_read with cdc.read guarded for the duration of the call."""
    def cmd_read(self, *args, **kwargs):
        cdc = self.cdc
        had = 'read' in vars(cdc)
        saved = vars(cdc).get('read')
        cdc.read = make_guarded_read(cdc.read, limit, clock)
        try:
            return orig(self, *args, **kwargs)
        finally:
            if had:
                cdc.read = saved
            else:
                del cdc.read
    return cmd_read


def patch(limit):
    """Install the longer wait; returns a note for the log when edlclient is not as expected (edl then runs as is)."""
    try:
        from edlclient.Library import firehose as fh
    except Exception as e:      # noqa: BLE001 - any import problem: run edl unchanged
        return f'edl_launch: edlclient.Library.firehose not importable ({type(e).__name__}), edl runs unchanged'
    cls = getattr(fh, 'firehose', None)
    if cls is None or not callable(getattr(cls, 'wait_for_data', None)):
        return 'edl_launch: firehose.wait_for_data not present, edl runs unchanged'
    cls.wait_for_data = make_wait_for_data(limit)
    if callable(getattr(cls, 'cmd_read', None)):
        cls.cmd_read = make_cmd_read(cls.cmd_read, limit)
    else:
        return 'edl_launch: firehose.cmd_read not present, reads are not guarded'
    return None


def main():
    note = patch(ack_timeout())
    if note:
        print(note, flush=True)
    from edlclient.edl import run
    sys.argv[0] = 'edl'
    return run()


if __name__ == '__main__':
    sys.exit(main())
