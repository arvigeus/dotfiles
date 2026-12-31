# Television

Browse public IPTV channels with country, language and category filters, local
favorites, and alternate streams/qualities. Enter or Play opens your normal mpv
window and hides the browser. Closing Television from Spaces also stops its
player; hiding Television preserves playback.

The calendar appears beside a stream when current or upcoming programmes
are available. Listings load in the background and use local time.

Playback uses your existing mpv controls and configuration. Some channels are
region restricted or off-air; try another stream when available. Favorites and
the saved channel directory remain available offline, but watching needs a
connection. Refresh updates the directory. No account or Nextcloud setup is needed.

Channel data comes from [IPTV-org](https://github.com/iptv-org/iptv). See
[architecture](ARCHITECTURE.md) for playback, storage and validation details.

The download icon exports the selected stream quality to a private M3U8 file
in Downloads. The playlist contains the stream URL, which may expire.
