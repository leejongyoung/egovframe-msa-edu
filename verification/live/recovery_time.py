"""Locate an exclusive UTC recovery boundary in the fixture's InnoDB row logs."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import subprocess as sp
import tempfile

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
XID = re.compile(rb'^#(\d{6}\s+\d{1,2}:\d\d:\d\d) server id \d+\s+end_log_pos (\d+)\s+.*\bXid = \d+')


def commits(lines, name, legacy):
    pending = False
    stamp = None
    for line in lines:
        if not line.startswith(b'#'):
            continue
        if b'GTID\tlast_committed=' in line:
            if pending:
                raise ValueError('Expected transactional row changes, not DDL or an incomplete group')
            pending = True
        elif line.startswith(b'# immediate_commit_timestamp=') and not legacy:
            stamp = EPOCH + timedelta(microseconds=int(line.split(b'=', 1)[1].split()[0]))
        elif match := XID.match(line):
            if legacy:
                # 5.7 has no commit microseconds. Use the Xid event's UTC second, not BEGIN.
                stamp = datetime.strptime(match[1].decode(), '%y%m%d %H:%M:%S').replace(tzinfo=timezone.utc)
            if not stamp or stamp == EPOCH:
                raise ValueError('Missing transaction timestamp')
            yield stamp, (name, int(match[2]))
            pending = False
            stamp = None
    if pending or stamp is not None:
        raise ValueError('Unfinished transaction in binary log')


def position_before(events, cutoff, legacy=False):
    if cutoff.utcoffset() is None:
        raise ValueError('A timezone-aware cutoff is required')
    if legacy and cutoff.microsecond:
        raise ValueError('MySQL 5.7 only supplies whole event seconds')
    selected = None
    crossed = False
    for stamp, position in events:
        if stamp >= cutoff:
            crossed = True
        elif crossed:
            raise ValueError('Clock reversal across cutoff: no consistent log prefix')
        else:
            selected = position
    if selected is None or not crossed:
        raise ValueError('Transactions do not bracket the requested time')
    return selected


def locate(reader, folder, logs, start, cutoff, legacy):
    def events():
        for index, path in enumerate(logs):
            # Decode one file at a time so that positions stay paired with their source file.
            with tempfile.TemporaryFile() as metadata:
                sp.run(['docker', 'run', '--rm', '--network', 'none', '-e', 'TZ=UTC',
                        '-v', f'{folder}:/logs:ro', reader, '--base64-output=DECODE-ROWS',
                        f'--start-position={start[1] if index == 0 else 4}', path],
                       stdout=metadata, check=True)
                metadata.seek(0)
                yield from commits(metadata, Path(path).name, legacy)

    return position_before(events(), cutoff, legacy)
