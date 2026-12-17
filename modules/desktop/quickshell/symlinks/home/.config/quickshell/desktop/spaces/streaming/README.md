# Streaming

YouTube search, followed channels, creator posts and offline downloads in
the Spaces drawer. Videos open in your native mpv player, with its usual captions,
speed, quality controls and playback resume. Follow a channel URL or `@handle`
to build your feed; search also accepts video URLs.

Members-only uploads are hidden. **Posts** combines your followed creators' public
updates, images, polls and shared videos. Voting and comments open on YouTube.
**Open on YouTube** uses your browser when a video requires sign-in.

**Summarize video** and **Ask Gemini** analyze the actual public video on request.
Answers are cached. These actions send the video URL and your question to Gemini;
API quotas apply. The key lives in
`~/.config/quickshell/desktop/integrations/gemini-api-key`.

The **Downloads** tab lists available video and audio formats and can
download a time range. Video cuts may begin a few seconds early. Videos go to
`~/Videos/Streaming`; Opus and AAC audio is saved without re-encoding, with tags
and cover art, in `~/Music`. Other audio formats go to `~/Videos/Streaming`.
Music downloads appear in My Library for metadata review and explicit upload.

Playback, downloads and analysis continue while hidden. The bell shows progress
and cancellation; closing Streaming stops its owned work. Completed files stay.
Downloaded media needs a separate media backup. Keep yt-dlp current if YouTube stops
working. See [ARCHITECTURE.md](ARCHITECTURE.md) for configuration and internals.
