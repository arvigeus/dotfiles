# Books

Browse books, audiobooks, manga, comics and periodicals with favorites, author profiles,
editions and release lists. Local ebooks open in the system reader. Put ebook
files anywhere under the XDG Documents `Books` folder, then use **My Library →
Refresh**: recognized files are added at once and any it cannot identify open a
review where you choose their catalogue match. **Find** searches qBittorrent and
any configured private providers.

No account or API key is required. Optional settings live in
`~/.config/quickshell/desktop/spaces/books/books.json`; see
[books.example.json](books.example.json). Enable private packages alongside `open-library`
in `providers.json` (mode 0600). An optional `contact`
email identifies Open Library requests. Language filters use three-letter codes
such as `eng` or `vie`. Downloaded books go beneath the XDG Documents `Books`
folder.

Ebook files require their own backup. Reading opens your browser or installed
reader (Okular reads EPUB, PDF, MOBI and comic archives, not AZW3); reading
progress is not synchronized.

See [architecture](ARCHITECTURE.md) for providers, matching and storage.

Use the filter button in **Browse** to choose a catalogue. **Internet Archive
only** limits Books to public scans. **Comics** and **Periodicals** search the
Archive directly. **Manga** uses AniList for discovery and MangaDex for
English chapters.

**Audiobooks** shows Apple Books listings. Enable **Internet Archive only**
for playable LibriVox recordings. **Listen** resumes in Music, or choose a
specific chapter. Books and Music share listening progress on this desktop.

Open **Issues & volumes** or **Volumes & chapters** to filter releases and
read them in the browser. Missing numbers between releases offer a search on
your first configured search site, falling back to Internet Archive.

**Read online** groups scan, Open Library and configured provider options.
The menu beside the search field lists sites that accept a text query.
Links on a work can use its ISBN instead.
Search also accepts Open Library work and edition links, Goodreads books and
WorldCat records. Matching depends on Open Library's identifiers.
