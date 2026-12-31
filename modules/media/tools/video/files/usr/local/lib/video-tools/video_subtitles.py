"""One dialog, one video, one in-memory OpenSubtitles search session."""

import json
import os
import re
import sys
from pathlib import Path

sys.path.append(
    str(
        Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
        / 'quickshell/desktop'
    )
)
from spaces.movies.local import episode_numbers
from spaces.movies.subtitle_backend import SubtitleBackend, SubtitleError


class VideoSubtitles(SubtitleBackend):
    def __init__(self, video, **kwargs):
        super().__init__(data=None, **kwargs)
        self.video = Path(video)
        self.record = None

    def registered(self, path):
        if (
            path != str(self.video)
            or not self.video.is_file()
            or self.video.is_symlink()
        ):
            raise SubtitleError('The selected video is no longer available.')
        return self.video, self.record

    def handle(self, request):
        op = request['op']
        if op == 'defaults':
            return {'languages': self.languages() or ['en']}
        request['path'] = str(self.video)
        if op == 'search':
            query = request['query'].strip().replace('_', ' ')
            episode = episode_numbers(query)
            if episode:
                query = re.split(r'(?i)\bS\d{1,2}[ ._-]*E\d{1,3}\b', query)[0]
            query = query.strip(' .-')
            if not query:
                raise SubtitleError('Enter a movie or series title.')
            self.record = {
                'kind': 'tv' if episode else 'movie',
                'title': {'title': query},
            }
            if episode:
                self.record.update(season=episode[0], episode=episode[1])
            return self.search(request)
        if op == 'download':
            return self.download(request)
        raise SubtitleError('Unknown subtitle request.')


if __name__ == '__main__':
    backend = VideoSubtitles(sys.argv[1])
    for line in sys.stdin:
        try:
            reply = backend.handle(json.loads(line))
        except (SubtitleError, ValueError, OSError) as error:
            reply = {'error': str(error)}
        print(json.dumps(reply), flush=True)
