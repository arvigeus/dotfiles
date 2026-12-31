"""On-demand XMLTV indexes, rebuilt outside the catalogue and player queues."""

from contextlib import closing
from datetime import datetime, timezone
import gzip
from http.client import HTTPException
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from urllib.request import Request
from xml.etree import ElementTree as ET
import zlib

from spaces.movies.provider_http import open_provider
from spaces.television.storage import TelevisionError

SOURCES = {
    'atlas': 'https://broadcastatlas.com/guide.xml.gz',
    'kanya': 'https://epg.kanya.io/us/guide.xml.gz',
}
TTL = 6 * 3600
_refresh_lock = threading.Lock()


def timestamp(value):
    # XMLTV omits seconds on some feeds and defaults to UTC.
    value = value.replace(' ', '')
    stamp = datetime.fromisoformat(value[:8] + 'T' + value[8:])
    return int(
        (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()
    )


def programmes(source, now):
    parser = ET.XMLPullParser(['start', 'end'])
    root = None
    size = 0
    with gzip.GzipFile(fileobj=source) as stream:
        while chunk := stream.read(65536):
            size += len(chunk)
            if size > 100_000_000:
                raise TelevisionError('Programme guide is too large.')
            parser.feed(chunk)
            for event, node in parser.read_events():
                if root is None:
                    root = node
                    if root.tag != 'tv':
                        raise TelevisionError('Invalid programme guide.')
                if event != 'end' or node.tag != 'programme':
                    continue
                root.clear()
                channel = node.get('channel', '')
                if '.' not in channel:
                    continue
                try:
                    stop = timestamp(node.get('stop', ''))
                    if stop <= now:
                        continue
                    start = timestamp(node.get('start', ''))
                except (ValueError, OverflowError, OSError):
                    continue
                title = node.findtext('title', '').strip()
                if title and start < stop:
                    yield (
                        channel,
                        start,
                        stop,
                        title[:300],
                        node.findtext('sub-title', '').strip()[:300],
                        node.findtext('desc', '').strip()[:1500],
                    )
        parser.close()


def refresh(path, url, now):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / 'guide.db'
        with open_provider(
            Request(url, headers={'User-Agent': 'QuickshellDesktop/1.0'}),
            timeout=12,
            error_type=TelevisionError,
        ) as source:
            with closing(sqlite3.connect(temp)) as db, db:
                db.execute(
                    'CREATE TABLE guide (channel TEXT, start INTEGER, stop INTEGER, title TEXT, subtitle TEXT, description TEXT, PRIMARY KEY(channel,start)) WITHOUT ROWID'
                )
                db.executemany(
                    'INSERT OR IGNORE INTO guide VALUES (?,?,?,?,?,?)',
                    programmes(source, now),
                )
                if not db.total_changes:
                    raise TelevisionError('Empty programme guide.')
        os.replace(temp, path)


def indexes(cache, now, failures, query):
    for name, url in SOURCES.items():
        path = cache / (name + '.sqlite')
        try:
            with _refresh_lock:
                if not path.exists() or path.stat().st_mtime + TTL < now:
                    refresh(path, url, now)
        except (
            OSError,
            EOFError,
            zlib.error,
            ET.ParseError,
            HTTPException,
            sqlite3.Error,
            ValueError,
        ) as error:
            failures.append(
                str(error)
                if isinstance(error, TelevisionError)
                else 'Guide unavailable.'
            )
        if not path.exists():
            continue
        try:
            with closing(sqlite3.connect(path)) as db:
                db.row_factory = sqlite3.Row
                yield from query(db)
        except sqlite3.Error:
            failures.append('Unreadable programme guide.')


def availability(cache):
    now = int(time.time())
    expiry = {}

    def coverage(db):
        return db.execute(
            'SELECT channel, max(stop) FROM guide WHERE stop > ? GROUP BY channel',
            (now,),
        )

    for key, stop in indexes(cache, now, [], coverage):
        expiry[key] = max(expiry.get(key, 0), stop)
    return expiry


def schedule(cache, channel, feed, now=None):
    now = int(time.time()) if now is None else now
    failures = []

    def lookup(db):
        for key in [channel + '@' + feed, channel] if feed else [channel]:
            rows = db.execute(
                'SELECT start,stop,title,subtitle,description FROM guide WHERE channel=? AND stop>? ORDER BY start LIMIT 100',
                (key, now),
            ).fetchall()
            if rows:
                yield [dict(row) for row in rows]
                return

    rows = next(indexes(cache, now, failures, lookup), None)
    if rows:
        return rows
    if failures:
        raise TelevisionError('No matching schedule. ' + failures[0])
    return []
