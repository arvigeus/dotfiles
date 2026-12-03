"""Conditional DAV writes. Server versions are checked at the commit itself."""

from pathlib import PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
import xml.etree.ElementTree as ET

from integrations import nextcloud
from spaces.books.jobs import check_cancelled, progress
from spaces.music.records import MusicError


class UploadBody:
    def __init__(self, stream):
        self.stream = stream
        self.total = stream.seek(0, 2)
        stream.seek(0)
        self.done = 0

    def read(self, size=-1):
        if self.done >= self.total:
            return b''
        check_cancelled()
        data = self.stream.read(size)
        self.done += len(data)
        progress(
            done=self.done,
            total=self.total,
            unit='bytes',
            detail='Uploading to Nextcloud…',
        )
        return data


class RemoteFiles:
    def __init__(self, account=None):
        account = nextcloud.load_account() if account is None else account
        if not account:
            raise MusicError('Restore the shared Nextcloud account first.')
        self.dav = nextcloud.DAVClient(
            account,
            scope='remote.php/dav/files/' + quote(account['username'], safe='') + '/',
        )

    def url(self, path):
        parts = PurePosixPath(path).parts
        if not parts or any(part in ('/', '.', '..') for part in parts):
            raise MusicError('Invalid server file path.')
        return self.dav.home + '/'.join(quote(part, safe='') for part in parts)

    def etag(self, rel):
        body = b'<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
        document, _ = self.dav.request(
            'PROPFIND',
            self.url('Music/' + rel),
            body,
            {'Depth': '0', 'Content-Type': 'application/xml'},
        )
        value = ET.fromstring(document).findtext('.//{DAV:}getetag')
        if not value or value.startswith('W/') or any(c in value for c in '\r\n'):
            raise MusicError('The server did not provide a safe file version.')
        return value

    def versions(self, directory):
        """Return the ETags of the direct children of a Music directory."""
        url = self.url('Music/' + directory) + '/'
        body = b'<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
        try:
            document, _ = self.dav.request(
                'PROPFIND', url, body, {'Depth': '1', 'Content-Type': 'application/xml'}
            )
        except nextcloud.NextcloudError as error:
            cause = error.__cause__
            # Subsonic may still list songs from a removed directory.
            if directory and isinstance(cause, HTTPError) and cause.code == 404:
                return {}
            raise
        prefix = unquote(urlsplit(url).path)
        versions = {}
        found_directory = False
        for entry in ET.fromstring(document).findall('{DAV:}response'):
            path = unquote(urlsplit(entry.findtext('{DAV:}href', '')).path)
            if path.rstrip('/') == prefix.rstrip('/'):
                found_directory = True
            if not path.startswith(prefix):
                continue
            name = path[len(prefix) :]
            if not name or '/' in name:
                continue
            versions[name] = None
            for prop in entry.findall('{DAV:}propstat'):
                if prop.findtext('{DAV:}status', '').split()[1:2] == ['200']:
                    value = prop.findtext('{DAV:}prop/{DAV:}getetag', '')
                    if value and not value.startswith('W/'):
                        versions[name] = value
        if not found_directory:
            raise MusicError('Nextcloud did not return the Music directory.')
        return versions

    def parents(self, path):
        for parent in reversed(PurePosixPath(path).parents):
            if str(parent) == '.':
                continue
            url = self.url(str(parent)) + '/'
            try:
                self.dav.request('MKCOL', url)
            except nextcloud.NextcloudError:
                self.dav.request('PROPFIND', url, headers={'Depth': '0'})

    def upload(self, path, rel, expected, history, sha1=''):
        destination = self.url('Music/' + rel)
        self.parents('Music/' + rel)
        if expected:
            backup = 'Music-history/' + history + '/' + rel
            self.parents(backup)
            # COPY retains the source and its ETag. Moving it away before PUT
            # would make an If-Match precondition impossible to enforce.
            self.dav.request(
                'COPY',
                destination,
                headers={
                    'Destination': self.url(backup),
                    'Overwrite': 'F',
                    'If-Match': expected,
                },
            )
        check_cancelled()
        headers = {
            'Content-Type': 'application/octet-stream',
            'Content-Length': str(path.stat().st_size),
            'X-OC-Mtime': str(int(path.stat().st_mtime)),
        }
        headers.update({'If-Match': expected} if expected else {'If-None-Match': '*'})
        if sha1:
            # Nextcloud stores it, so verification and later downloads can
            # compare hashes instead of reading the whole file again.
            headers['OC-Checksum'] = 'SHA1:' + sha1
        with path.open('rb') as stream:
            _, response = self.dav.request(
                'PUT', destination, UploadBody(stream), headers, timeout=300
            )
        return response.get('ETag') or response.get('Etag') or ''
