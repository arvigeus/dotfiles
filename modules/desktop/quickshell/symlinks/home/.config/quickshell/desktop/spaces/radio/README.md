# Radio

Browse Radio Browser stations by name, country and genre, save favorites, and
choose between a station's stream qualities. Playback continues while Radio is
hidden; closing it from Spaces stops playback.
The Sound drawer also offers playback controls while Radio is hidden.

The **Ambient mixer** tab blends ten offline sounds and online
recordings, alone or over a station. Named mixes work with Lurkle library
imports and exports. Added recordings need a connection on first play.

Added recordings stay available across mixes and start at zero volume on
reopening. Removing one leaves saved mixes that use it intact.

Wikimedia Commons search works without an account. For Freesound search, put
your API token in `~/.config/quickshell/desktop/spaces/radio/freesound-token`
with mode `600`. The token isn't needed to play Café or imported previews.

Enter plays the selected station. Space pauses or resumes playback. Favorites
and previous search results remain available offline; streams still need a
connection. Listening needs no account.

Favorites also sync with Nextcloud Music using the shared Nextcloud account.
Matched stations show catalogue names, metadata and quality choices; unmatched
streams remain usable as custom favorites. Sync runs on opening/returning, after
favorite changes, and every minute while visible. Refresh also syncs favorites;
offline changes retry when you return.

See [architecture](ARCHITECTURE.md) for storage, restore and validation details.

The download icon exports the selected stream quality to a private M3U8 file
in Downloads. The playlist contains the stream URL, which may expire.
