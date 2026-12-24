# Books

Open Library discovery and search, favorites, author profiles and editions in a
fullscreen cover browser. Local ebooks open in the system reader. Put ebook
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

In **Browse**, **Internet Archive** shows public scans indexed by Open Library.
**Manga** uses AniList. Use the filter button to show the catalogue selector and
filters in the toolbar. The menu beside the search field also lists configured
sites that accept a text query. **Web links** on a work can use its ISBN instead.
Search also accepts Open Library work and edition links, Goodreads books and
WorldCat records. Matching depends on Open Library's identifiers.
