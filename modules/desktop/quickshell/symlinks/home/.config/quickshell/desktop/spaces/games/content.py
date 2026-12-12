"""Native store content labels. Missing or malformed labels remain unknown."""

import os
import struct
import threading

from spaces.games import gog as gog_store

# Steam client appinfo.vdf v29: binary key/values whose keys index a string table.
APPINFO_MAGIC = 0x07564429
APPINFO_HEADER = 16
# appid and size, then state, update time, PICS token, SHA-1, change number and
# binary SHA-1 precede each app's key/values.
APPINFO_ENTRY = 8 + 60
MAX_APPINFO_BYTES = 128 * 1024 * 1024


def _steam_descriptors(ids):
    if not isinstance(ids, list) or any(type(value) is not int for value in ids):
        return None
    # Valve: Adult Only Sexual Content / Frequent Nudity or Sexual Content.
    # Some nudity (1), violence (2) and general mature content (5) don't qualify.
    if {3, 4}.intersection(ids):
        return True
    return False if set(ids).issubset({1, 2, 5}) else None


def steam_item(item, app_id):
    """Read one IStoreBrowseService/GetItems store item.

    Like the client cache, the store omits `content_descriptorids` when an app
    declares none. Unknown or region-restricted apps report another `success`.
    """
    if (
        not isinstance(item, dict)
        or item.get('success') != 1
        or str(item.get('appid')) != str(app_id)
    ):
        return None
    platforms = item.get('platforms')
    return {
        'nsfw': _steam_descriptors(item.get('content_descriptorids', [])),
        'linux': platforms.get('steamos_linux') is True
        if isinstance(platforms, dict)
        else None,
    }


def gog_nsfw_page(raw):
    """Product IDs and page count from one `tags=is:nsfw` catalogue page.

    Every product must carry the tag: if GOG ignored the filter, the page must
    not label the whole store NSFW.
    """
    products = raw.get('products') if isinstance(raw, dict) else None
    pages = raw.get('pages') if isinstance(raw, dict) else None
    if not isinstance(products, list) or type(pages) is not int or pages < 0:
        return None
    ids = []
    for product in products:
        if not isinstance(product, dict) or not isinstance(product.get('tags'), list):
            return None
        identifier = gog_store.product_id(product.get('id'))
        if not identifier or not any(
            isinstance(tag, dict) and tag.get('slug') == 'nsfw'
            for tag in product['tags']
        ):
            return None
        ids.append(identifier)
    return ids, pages


class SteamAppInfo:
    """Content descriptors and platforms from the Steam client's own app cache.

    The client keeps PICS data for owned and viewed apps, including the same
    `common/content_descriptors` the store API reports. Apps are parsed on
    demand and the index is rebuilt only when the file changes.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._version = None
        self._strings = []
        self._offsets = {}
        self._apps = {}

    def label(self, path, app_id):
        return (self.app(path, app_id) or {}).get('nsfw')

    def linux(self, path, app_id):
        return (self.app(path, app_id) or {}).get('linux')

    @staticmethod
    def _stamp(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def app(self, path, app_id):
        try:
            app_id = int(app_id)
            with self._lock:
                stamp = self._stamp(path.stat())
                if stamp == self._version:
                    if app_id in self._apps:
                        return self._apps[app_id]
                    if app_id not in self._offsets:
                        return None
                # Buffer the index walk, but read only the requested record on a hit.
                buffer_size = 65536 if stamp != self._version else 0
                with path.open('rb', buffering=buffer_size) as stream:
                    info = os.fstat(stream.fileno())
                    stamp = self._stamp(info)
                    if stamp != self._version:
                        self._offsets, self._strings, self._apps = {}, [], {}
                        self._version = None
                        if APPINFO_HEADER < info.st_size <= MAX_APPINFO_BYTES:
                            self._load(stream, info.st_size)
                        self._version = stamp
                    result = self._read(stream, app_id)
                    if self._stamp(os.fstat(stream.fileno())) != stamp:
                        self._version = None
                        return None
                    self._apps[app_id] = result
                    return result
        except (
            OSError,
            struct.error,
            ValueError,
            TypeError,
            IndexError,
            RecursionError,
        ):
            return None

    def _load(self, stream, size):
        magic, _, table = struct.unpack('<IIq', stream.read(APPINFO_HEADER))
        if magic != APPINFO_MAGIC or not APPINFO_HEADER <= table <= size - 4:
            return
        stream.seek(table)
        count = struct.unpack('<I', stream.read(4))[0]
        # Bound allocations even for a corrupt table filled with empty keys.
        if count > min(size - table - 4, 1_000_000):
            return
        strings = stream.read(size - table - 4).split(b'\0', count)
        if len(strings) <= count:
            return
        strings.pop()

        # Keep only entry offsets. Seek over the variable-length metadata and
        # decode a record only when this page asks for it.
        offsets, position = {}, APPINFO_HEADER
        while position + 4 <= table:
            stream.seek(position)
            app_id, length = struct.unpack('<II', stream.read(8))
            if not app_id:
                self._strings, self._offsets = strings, offsets
                return
            end = position + 8 + length
            if length < APPINFO_ENTRY - 8 or end > table:
                return
            offsets[app_id] = position
            position = end

    def _read(self, stream, app_id):
        position = self._offsets.get(app_id)
        if position is None:
            return None
        stream.seek(position)
        identifier, size = struct.unpack('<II', stream.read(8))
        length = size + 8 - APPINFO_ENTRY
        if (
            identifier != app_id
            or length <= 0
            or position + 8 + size > MAX_APPINFO_BYTES
        ):
            return None
        stream.seek(position + APPINFO_ENTRY)
        data = stream.read(length)
        if len(data) != length:
            return None
        values, _ = self._object(data, 0)
        appinfo = values.get(b'appinfo')
        common = appinfo.get(b'common') if isinstance(appinfo, dict) else None
        if not isinstance(common, dict) or not common.get(b'type'):
            return None
        descriptors = common.get(b'content_descriptors', {})
        oslist = common.get(b'oslist', '')
        ids = (
            [
                int(value) if isinstance(value, str) and value.isdigit() else value
                for value in descriptors.values()
            ]
            if isinstance(descriptors, dict)
            else None
        )
        return {
            # An app without the section declares no descriptors.
            'nsfw': _steam_descriptors(ids),
            # Discontinued ports can keep `linux` here; the store is preferred.
            'linux': 'linux' in oslist.split(',') if isinstance(oslist, str) else None,
        }

    def _object(self, data, position, depth=0):
        if depth > 32:
            raise ValueError('appinfo nesting is too deep')
        limit, result = len(data), {}
        while position < limit:
            kind = data[position]
            position += 1
            if kind in (8, 11):
                return result, position
            key = self._strings[struct.unpack_from('<I', data, position)[0]]
            position += 4
            if kind == 0:
                result[key], position = self._object(data, position, depth + 1)
            elif kind == 1:
                end = data.index(b'\0', position, limit)
                result[key] = data[position:end].decode('utf-8', 'replace')
                position = end + 1
            elif kind in (2, 4, 6):
                result[key] = struct.unpack_from('<i', data, position)[0]
                position += 4
            elif kind == 3:
                result[key] = struct.unpack_from('<f', data, position)[0]
                position += 4
            elif kind in (7, 10):
                result[key] = struct.unpack_from('<Q', data, position)[0]
                position += 8
            else:
                raise ValueError('unsupported appinfo value type')
        raise ValueError('truncated appinfo object')
