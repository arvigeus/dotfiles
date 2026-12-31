# Music

**My Library** opens all your Nextcloud songs alongside audio found in `~/Music`.
Search matches song titles, artist and album names, and lyrics. Use the icon
beside the search field to toggle lyric matches. Server lyrics become searchable
as the background index fills. The filter button reveals
Genres, Artists, Albums and Playlists with searchable lists. Artist
pages include a picture, biography, albums and a playable song collection.

Playback prefers cached files. New local songs appear automatically with an upload
indicator; **Not uploaded** shows just those songs. **Info** reuses available metadata
and reads missing tags, embedded lyrics and format details in the background through
WebDAV, without caching the song. **Edit metadata** enables editing immediately;
background values never replace your edits. **Fetch lyrics** explicitly looks for
lyrics and opens an editable draft, ready to save. Lyrics providers share
`~/.config/audio-tools/lyrics.json` with Audio tools.
**Save** downloads the song into `~/Music` if needed, applies your changes and uploads it; cover
editing supports MP3, FLAC, M4A and Opus and keeps the song's other tags. Failed uploads keep local edits for an explicit
retry. An unavailable field stays marked as not loaded; typing replaces its value,
and its clear button explicitly removes it.

The bottom player shows the current cover and opens song info. MPRIS controls map
transport, seeking, shuffle and repeat back to the active queue.

The path and **Move** action at the bottom are separate from metadata editing.
Moves preserve the audio extension and do not download uncached songs.
The notifications bell holds transfer progress and controls.

In **Browse**, choose **Podcasts**, **Live concerts** or **Audiobooks** for
public recordings. Search concerts by artist, venue or song. Song matches
depend on the uploader’s track list. Star a show or individual episode to
keep it in that source’s favorites.

Podcast episodes remember separate positions. Concerts and LibriVox books
resume the last track or chapter and play in order. Books shares the same
audiobook position. Shuffle and repeat preferences still apply to songs.

**YouTube Music** opens New releases. Press Enter to search across
categories or choose Songs, Albums, Artists or Playlists beside the search
field. Clear the search to return to releases. Playlists show up to 100 tracks.
A check mark shows songs already in My Library; a faint one means another album.
Songs YouTube Music cannot play are skipped.

**Download** lists the audio formats of a song, best first. Albums and playlists
save every song in its best format; repeating one fetches only what is missing.
Audio is never re-encoded. Songs are tagged with cover art and appear in My
Library for review and upload.

The antenna in the player keeps the current song and follows it with similar ones
from YouTube Music. It also works for songs in My Library.

Hover over a song or focus its row to check for an official video. When
YouTube Music identifies one, **Video** appears beside the duration. It opens
in an mpv window and replaces the audio queue. Some official videos may
be missed when titles or artist credits differ.

YouTube Music requires its private package, uv and a JavaScript
runtime such as Deno. The first search may need to install dependencies.
My Library uses the shared Nextcloud account, Music API key and rclone remote.
Optional Apple Music metadata supplies charts, release dates and missing
artist details. Close and reopen Music after changing provider settings.

Music never evicts cached songs or propagates filesystem deletions. Server errors
keep local edits; overwritten server versions are retained in `Music-history`.
Playback and transfers continue while hidden; closing the Space stops owned work.
See [ARCHITECTURE.md](ARCHITECTURE.md) for configuration and implementation details.

Paste a YouTube Music album or playlist link into Browse search and press Enter.
Open a playlist and choose **Use as homepage** to replace New releases.
