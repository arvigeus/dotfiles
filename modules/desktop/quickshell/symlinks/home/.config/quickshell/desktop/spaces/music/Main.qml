import QtQuick
import QtCore
import Quickshell
import QtQuick.Controls
import QtQuick.Layouts
import "../../ui"
import "../movies"
import "../radio" as RadioUi
import "../movies/Catalogue.js" as Models

Item {
    id: root
    objectName: "musicBrowser"
    property var host
    property bool active: false
    property var toolbarTarget: null
    property var backdropTarget: null
    property real toolbarHeight: 46
    // Browse always shows its search, but a new tab belongs to arrow navigation.
    property var initialFocus: searchOpen && !externalCatalogue ? search : list
    readonly property Item catalogueFocus: list
    readonly property list<Item> navigationTabs: [libraryTab, browseTab]
    property bool initialized: false
    property string section: "library"
    property var viewStates: ({})
    property var selectedCatalogue: null
    readonly property string catalogueId: selectedCatalogue?.id || ""
    property int formatRequest: 0
    property bool loadingFormats: false
    property string catalogueError: ""
    property var releaseRows: []
    property double releasesUpdated: 0
    property var videoResults: ({})
    // Catalogue songs already in My Library: true for the same album.
    property var ownedSongs: ({})
    property int radioRequest: 0
    property bool startingRadio: false
    property bool catalogueQueryPending: false
    Settings {
        id: discovery
        location: "file://" + (Quickshell.env("XDG_CONFIG_HOME") || Quickshell.env("HOME") + "/.config") + "/quickshell/desktop/spaces/music/music-ui.ini"
        property string playlistId: ""
        property string playlistTitle: ""
    }
    function setHomepage(item) {
        discovery.playlistId = item?.id || "";
        discovery.playlistTitle = item?.title || "";
        releaseRows = [];
        releasesUpdated = 0;
        if (catalogueRoot)
            browse(false, true);
        else
            history = history.map(view => view.entity ? view : Object.assign({}, view, {
                    needsBrowse: true,
                    query: ""
                }));
    }
    property string catalogueFilter: ""
    readonly property var audioSources: ["", "podcasts", "concerts", "audiobooks"]
    readonly property var sourceNames: [selectedCatalogue?.name || "YouTube Music", "Podcasts", "Live concerts", "Audiobooks"]
    property string audioSource: ""
    property bool audioFavorites: false
    readonly property bool listening: externalCatalogue && !!audioSource
    readonly property string catalogueName: sourceNames[audioSources.indexOf(audioSource)]
    property var progress: ({})
    property var stars: ({})

    function marked(item) {
        return stars[item.id] ?? !!item.favorite;
    }
    function toggleStar(item) {
        const enabled = !marked(item);
        service.request("audio-favorite", {item: item, enabled: enabled}, (_, failure) => {
            if (failure) {
                error = failure;
                return;
            }
            stars[item.id] = enabled;
            starsChanged();
            if (audioFavorites && !entity && listening)
                browse(false);
        });
    }
    function progressFor(item) {
        const latest = progress[item.collection];
        if (item.source !== "podcasts" && latest && latest.track !== item.id)
            return {seconds: 0, updated: 0};
        return progress[item.id];
    }
    function resumeAt(item) {
        return progressFor(item)?.seconds ?? item.resume ?? 0;
    }
    function resumeIndex(items) {
        let best = 0, latest = 0;
        for (let i = 0; i < items.length; ++i) {
            const stamp = progressFor(items[i])?.updated ?? items[i].updated ?? 0;
            if (stamp > latest) {
                best = i;
                latest = stamp;
            }
        }
        return best;
    }
    function changeAudioSource(value, incoming, chapter, play) {
        ++generation;
        audioSource = value;
        audioFavorites = false;
        entity = null;
        history = [];
        catalogueFilter = "";
        restoringView = true;
        search.clear();
        restoringView = false;
        searchOpen = true;
        searchDelay.stop();
        total = 0;
        hasMore = false;
        loading = false;
        updateRows([], false);
        if (incoming) {
            entity = incoming;
            entityReady = false;
            category = "songs";
            loadEntity(incoming, false, play, chapter);
        } else
            browse(false);
    }
    readonly property var catalogueFilters: selectedCatalogue?.filters || []
    readonly property bool externalCatalogue: section === "discover"
    readonly property bool catalogueRoot: externalCatalogue && !entity
    readonly property bool newReleases: catalogueRoot && !listening && !search.text.trim()
    property var savedViews: ({})
    // Actionable degraded states stay inline (shared header contract): the view's
    // saved-results warning, and local library problems shown in My Library.
    // Unlike error, neither stops pagination or offers Retry.
    property string warning: ""
    property string libraryWarning: ""
    property bool restoringView: false
    property string category: "songs"
    property string genreId: ""
    property string genreName: ""
    property bool searchOpen: false
    property bool includeLyrics: true
    property bool filtersOpen: false
    property bool compactRows: false
    property bool loading: false
    property bool appending: false
    property bool needsBrowse: false
    property bool genresLoading: false
    property bool hasMore: false
    property int total: 0
    property bool libraryIndexed: false
    property bool libraryIndexing: false
    property string libraryVersion: ""
    property string lyricsVersion: ""
    property string lyricsWarning: ""
    readonly property bool canSearchLyrics: section === "library" && category === "songs" && (!entity || (libraryIndexed && entity.kind !== "playlist" && ["nextcloud", "music-local"].includes(entity.source)))
    readonly property bool lyricSearch: includeLyrics && canSearchLyrics
    property string libraryIndexMessage: ""
    property bool checkingIndex: false
    property int offset: 0
    property string cursor: ""
    property int generation: 0
    property var rows: []
    property var genres: []
    property var entity: null
    property bool entityReady: true
    property var entityRows: ({
            songs: [],
            artists: [],
            albums: []
        })
    property var entityPaging: ({})
    property var history: []
    property string error: ""
    property string saveError: ""
    property bool pendingOnly: false
    property bool refreshingFiles: false
    property string localVersion: ""
    property var artistDetails: ({})
    property int artistGeneration: 0
    property bool checkingLocal: false
    ListModel {
        id: catalogue
    }
    Rectangle {
        objectName: "musicBackground"
        parent: root.backdropTarget || root
        anchors.fill: parent
        z: root.backdropTarget ? 0 : -1
        color: "#000000"
        visible: root.active
    }
    MusicService {
        id: service
        active: root.active
        observeBackgroundJobs: true
        onFailed: message => root.error = message
        onJobStartFailed: message => root.reportJobStartFailure(message)
        onJobFinished: job => {
            const notified = root.notifyJob(job, service);
            const failure = job.error || job.result?.error;
            if (failure) {
                // A cancellation is the user's own request, not a page failure.
                if (!notified && job.state !== "cancelled")
                    root.error = failure;
            } else {
                const args = service.jobRequests[job.job_id]?.args || {};
                const saved = ({});
                for (const song of (args.items || [args.item]).filter(Boolean))
                    saved[song.id] = true;
                root.markOwned(saved);
                root.observeFiles();
            }
        }
    }
    Worker {
        id: cloudService
        objectName: "musicCloudService"
        backendDirectory: "spaces/music"
        // The first library page always needs this worker. Start alongside init.
        backend: "cloud.py"
        spaceId: "music"
        serviceName: "My Library"
        onFailed: message => root.error = message
    }
    MusicService {
        id: cacheService
        objectName: "musicFileService"
        backend: "local_files.py"
        serviceName: "Music files"
        startOnDemand: true
        active: root.active
        observeBackgroundJobs: true
        onJobStartFailed: message => root.reportJobStartFailure(message)
        onJobFinished: job => {
            const notified = root.notifyJob(job, cacheService);
            if (root.info?.busy && String(job.job_id) === root.info.jobId)
                root.info.complete(job.result || {}, job.error || (job.state === "cancelled" ? "Operation cancelled." : ""));
            else if (job.error && !notified && job.state !== "cancelled")
                root.error = job.error;
            root.observeFiles(true);
        }
    }
    MusicPlayback {
        id: playback
        service: service
        controller: root
        active: root.active
        onCheckpointed: (trackId, collection, seconds, finished) => {
            const mark = {track: trackId, seconds: seconds, updated: finished ? 0 : Date.now() / 1000};
            root.progress[trackId] = mark;
            root.progress[collection] = mark;
            root.progressChanged();
        }
        onVideoReady: if (root.active)
            root.host?.hide()
    }
    Worker {
        id: covers
        objectName: "musicArtworkService"
        backendDirectory: "spaces/music"
        backend: "artwork.py"
        spaceId: "music"
        serviceName: "Music artwork"
        startOnDemand: true
    }
    property var deliverNotification: (title, body) => Quickshell.execDetached(["notify-send", "--app-name=Music", "--icon=audio-x-generic", "--", title, String(body).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")])
    function reportJobStartFailure(message) {
        activity.reportError("Music transfer", message);
        deliverNotification("Music transfer", message);
    }
    function visibleJob(job, owner) {
        return (owner.jobRequests[job.job_id]?.args.action || job.result?.action) !== "info";
    }
    function notifyJob(job, owner) {
        if (!visibleJob(job, owner) || job.state === "cancelled")
            return false;
        const action = owner.jobRequests[job.job_id]?.args.action || job.result?.action;
        const failure = job.error || job.result?.error;
        if (failure) {
            deliverNotification(job.title || "Music", failure);
            return true;
        }
        if (action !== "save" && action !== "lyrics") {
            deliverNotification(job.title || "Music", job.result?.message || "Completed.");
            return true;
        }
        return false;
    }
    OperationCenter {
        id: activity
        objectName: "musicNotifications"
        parent: root
        heading: "Notifications"
        iconName: "bell"
        showEmpty: true
        jobs: service.jobs.filter(job => root.visibleJob(job, service)).concat(cacheService.jobs.filter(job => root.visibleJob(job, cacheService)))
        onCancelRequested: id => {
            if (cacheService.jobs.some(job => job.job_id === id))
                cacheService.cancelJob(id);
            else
                service.cancelJob(id);
        }
        onActionRequested: job => {
            if (cacheService.jobs.some(item => item.job_id === job.job_id))
                cacheService.retryJob(job.job_id);
            else
                service.retryJob(job.job_id);
        }
    }

    function recordKey(item) {
        return String(item?.source || "") + "|" + String(item?.kind || "") + "|" + String(item?.id || "");
    }
    function playUri(uri) {
        const value = String(uri || "");
        const isLocalFile = /^file:\/\/(?:localhost)?\//i.test(value);
        if (!isLocalFile && !/^https?:\/\//i.test(value))
            return;
        const path = isLocalFile ? value.replace(/^file:\/\/(?:localhost)?/i, "") : value.replace(/^https?:\/\/[^/?#]*/i, "");
        const name = path.split(/[?#]/, 1)[0].split('/').filter(Boolean).pop();
        let title = name || value;
        if (name) {
            try {
                title = decodeURIComponent(name);
            } catch (_) {
                title = name;
            }
        }
        playback.playSongs([
            {
                id: uri,
                kind: "song",
                source: "mpris-uri",
                uri: uri,
                title: title,
                artist: "",
                duration: 0
            }
        ], 0);
    }
    function fileAction(action, song) {
        cacheService.startJob("file-job", {
            action: action,
            song: song || {},
            title: "Cache song"
        });
    }
    function observeFiles(force) {
        if (!active || section !== "library" || refreshingFiles)
            return;
        refreshingFiles = true;
        cloudService.request("local-refresh", {
            refresh: !!force
        }, (result, failure) => {
            refreshingFiles = false;
            if (failure) {
                libraryWarning = failure;
                return;
            }
            libraryWarning = result.warning || "";
            if (result.version && result.version !== localVersion) {
                localVersion = result.version;
                applyIndex(result.index, false);
                if (section === "library") {
                    if (loading)
                        needsBrowse = true;
                    else
                        browse(false, false, true);
                }
            }
        });
    }
    function applyIndex(info, requery) {
        if (!info)
            return;
        const changed = info.ready && (!libraryIndexed || String(info.version) !== libraryVersion);
        const lyricsChanged = String(info.lyricsVersion || "") !== lyricsVersion;
        libraryIndexed = !!info.ready;
        libraryIndexing = !!info.indexing;
        if (info.version)
            libraryVersion = String(info.version);
        if (requery || !lyricSearch || !search.text.trim())
            lyricsVersion = String(info.lyricsVersion || "");
        else if (lyricsChanged)
            Qt.callLater(indexStatus);
        lyricsWarning = info.lyricsError || "";
        const count = (info.loaded || 0).toLocaleString() + " songs";
        libraryIndexMessage = !libraryIndexing ? "" : info.phase === "checking" ? "" : info.phase === "lyric-files" ? "Checking lyric file versions…" : (info.phase === "lyrics" ? "Indexing song lyrics · " : "Caching library metadata · ") + count;
        if (requery && section === "library" && (changed || (lyricsChanged && lyricSearch && search.text.trim())))
            browse(false, false, true);
    }
    function indexStatus() {
        if (!active || section !== "library" || checkingIndex)
            return;
        checkingIndex = true;
        cloudService.request("index-status", {}, (result, failure) => {
            checkingIndex = false;
            if (!failure)
                applyIndex(result, true);
        });
    }
    function refreshLocal() {
        if (!active || checkingLocal)
            return;
        const targets = [], positions = ({});
        for (const child of list.contentItem.children)
            if (child.record && !child.pooled && child.y + child.height >= list.contentY && child.y <= list.contentY + list.height && ["nextcloud", "music-local"].includes(child.record.source)) {
                targets.push(child.record);
                positions[recordKey(child.record)] = child.index;
            }
        if (!targets.length)
            return;
        const token = generation;
        checkingLocal = true;
        cacheService.request("states", {
            items: targets
        }, (result, failure) => {
            checkingLocal = false;
            if (failure || token !== generation)
                return;
            let next = null;
            for (const state of result) {
                const key = recordKey(state), index = positions[key];
                if (index === undefined || !rows[index] || recordKey(rows[index]) !== key)
                    continue;
                const old = rows[index];
                if (old.local === state.local && old.localPath === state.localPath && old.pendingUpload === state.pendingUpload)
                    continue;
                if (!next)
                    next = rows.slice();
                next[index] = Object.assign({}, old, state);
                catalogue.setProperty(index, "payload", JSON.stringify(next[index]));
            }
            if (next)
                rows = next;
        });
    }
    function activate() {
        if (active)
            initialFocus.forceActiveFocus();
    }
    function initialize() {
        loading = true;
        error = "";
        service.request("init", {}, (result, failure) => {
            loading = false;
            if (failure) {
                error = failure;
                return;
            }
            const settings = result.settings || {};
            section = "library";
            selectedCatalogue = result.catalogues?.[0] || null;
            catalogueError = result.catalogueError || "";
            savedViews = settings.views || ({});
            compactRows = settings.compactRows === true;
            includeLyrics = settings.includeLyrics !== false;
            category = "songs";
            pendingOnly = false;
            genreId = "";
            genreName = "";
            initialized = true;
            browse(false);
            observeFiles();
        });
    }
    function persist() {
        if (!initialized)
            return;
        if (!externalCatalogue)
            savedViews = Object.assign({}, savedViews, {
                [section]: {
                    category: entity ? (history[0]?.category || "songs") : category,
                    genreId: genreId,
                    genreName: genreName,
                    pending: pendingOnly
                }
            });
        service.request("settings-save", {
            settings: {
                section: section,
                compactRows: compactRows,
                includeLyrics: includeLyrics,
                views: savedViews
            }
        }, (result, failure) => saveError = failure || "");
    }
    function loadGenres() {
        if (genres.length || genresLoading)
            return;
        const owner = section, provider = catalogueId;
        genresLoading = true;
        cloudService.request("genres", {}, (result, failure) => {
            if (owner !== section || provider !== catalogueId)
                return;
            genresLoading = false;
            if (failure)
                error = failure;
            else
                genres = result;
        });
    }
    function updateRows(items, append, preservePosition) {
        const current = preservePosition && rows[list.currentIndex];
        const scroll = list.contentY;
        rows = Models.update(catalogue, rows, items || [], append, recordKey);
        if (!append && current) {
            const key = recordKey(current);
            const index = rows.findIndex(row => recordKey(row) === key);
            list.currentIndex = rows.length ? Math.max(0, index) : -1;
            list.contentY = scroll;
        } else if (!append) {
            list.currentIndex = rows.length ? 0 : -1;
            list.positionViewAtBeginning();
        }
        pagination.restart();
        if (externalCatalogue && !listening)
            checkOwned();
    }
    function markOwned(songs) {
        ownedSongs = Object.assign({}, ownedSongs, songs);
    }
    function checkOwned() {
        const songs = rows.filter(row => row.kind === "song" && ownedSongs[row.id] === undefined).map(row => ({
                    id: row.id,
                    title: row.title,
                    artistNames: row.artistNames || [],
                    album: row.album || ""
                }));
        if (songs.length)
            cloudService.request("owned", {
                items: songs
            }, (result, failure) => {
                if (!failure)
                    markOwned(result.owned);
            });
    }
    function startRadio(song) {
        const key = recordKey(song), token = ++radioRequest;
        if (playback.currentTrackKey !== key)
            playback.playSongs([song], 0);
        startingRadio = true;
        error = "";
        service.request("catalogue-radio", {
            providerId: catalogueId,
            item: song
        }, (result, failure) => {
            if (token !== radioRequest)
                return;
            startingRadio = false;
            if (failure) {
                error = failure;
                return;
            }
            // The listener may have moved on while the station loaded.
            if (playback.currentTrackKey !== key)
                return;
            const title = String(song.title || "").toLocaleLowerCase();
            playback.continueWith(result.items.filter((item, index) => item.id !== song.id && (index || item.title.toLocaleLowerCase() !== title)));
        });
    }
    function checkVideo(song) {
        const id = song.id;
        if (videoResults[id] !== undefined)
            return;
        // Coalesce checks even if scrolling destroys the requesting delegate.
        videoResults[id] = null;
        service.request("official-video", {
            providerId: catalogueId,
            item: song
        }, (result, failure) => {
            if (failure) {
                delete videoResults[id];
                return;
            }
            videoResults[id] = result.videoId || "";
            const keys = Object.keys(videoResults);
            if (keys.length > 256)
                delete videoResults[keys.find(key => videoResults[key] !== null)];
            videoResultsChanged();
        });
    }
    function clearCatalogueSearch() {
        ++formatRequest;
        loadingFormats = false;
        downloadMenu.close();
        catalogueQueryPending = true;
        ++generation;
        loading = false;
        error = "";
        cursor = "";
        total = 0;
        hasMore = false;
        updateRows([], false);
    }
    function browse(append, refresh, preserveScroll) {
        if (!initialized)
            return;
        if (!active) {
            needsBrowse = true;
            return;
        }
        if (append && (loading || searchDelay.running || !hasMore))
            return;
        needsBrowse = false;
        searchDelay.stop();
        error = "";
        warning = "";
        const token = ++generation;
        appending = !!append;
        if (!append)
            loading = false;
        if (!append) {
            offset = 0;
            cursor = "";
            hasMore = false;
        }
        if (externalCatalogue && entity) {
            if (!entityReady || refresh)
                loadEntity(entity, refresh);
            else
                renderEntity(false);
            return;
        }
        if (catalogueRoot && listening) {
            loading = true;
            catalogueQueryPending = false;
            service.request("listening", {
                source: audioSource, query: search.text.trim(), favorites: audioFavorites,
                offset: offset, refresh: !!refresh
            }, (result, failure) => {
                if (token !== generation)
                    return;
                loading = false;
                if (failure) {
                    error = failure;
                    return;
                }
                updateRows(result.items, append);
                total = result.total ?? rows.length;
                offset = Number(result.next || 0);
                hasMore = !!offset;
                pagination.restart();
            });
            return;
        }
        if (catalogueRoot) {
            if (!catalogueId) {
                error = catalogueError || "Enable YouTube Music in providers.json or choose another source.";
                return;
            }
            // onTextChanged can run before the newReleases binding updates.
            const query = search.text.trim();
            catalogueQueryPending = false;
            if (catalogueId === "youtube" && query.startsWith("https://")) {
                const match = query.match(/^https:\/\/(?:music\.|www\.)?youtube\.com\/(?:browse\/([A-Za-z0-9_-]+)|(?:playlist|watch)\?(?:[^#]*&)?list=([A-Za-z0-9_-]+))(?:[/?&#]|$)/);
                if (!match) {
                    error = "Paste a YouTube Music album or playlist link.";
                    return;
                }
                const type = match[2] ? "playlist" : match[1].startsWith("UC") ? "artist" : "album";
                const id = match[2] || match[1];
                select({
                    source: "catalogue:youtube",
                    kind: type,
                    id: type + ":" + id,
                    title: id,
                    name: id
                });
                return;
            }
            const homepage = catalogueId === "youtube" && !query && discovery.playlistId;
            if (!query && releaseRows.length) {
                updateRows(releaseRows, false);
                if (!refresh && Date.now() - releasesUpdated < 15 * 60 * 1000)
                    return;
            }
            loading = true;
            service.request(homepage ? "catalogue-entity" : query ? "catalogue-search" : "catalogue-releases", {
                itemId: homepage || "",
                providerId: catalogueId,
                filter: catalogueFilter,
                query: query,
                cursor: cursor
            }, (result, failure) => {
                if (token !== generation)
                    return;
                loading = false;
                if (failure) {
                    error = catalogueName + ": " + failure;
                    return;
                }
                if (homepage)
                    result = {
                        items: result.songs || [],
                        cursor: "",
                        hasMore: false
                    };
                if (!query) {
                    if (!result.items.length) {
                        error = homepage ? "This playlist is empty." : "No new releases available. Try again later.";
                        return;
                    }
                    releaseRows = result.items;
                    releasesUpdated = Date.now();
                }
                const previous = rows.length;
                updateRows(result.items, append);
                cursor = result.cursor;
                hasMore = result.hasMore && (!append || rows.length > previous);
            });
            return;
        }
        if (entity) {
            if (["nextcloud", "music-local"].includes(entity.source) && entity.kind !== "playlist" && libraryIndexed && entityReady && !refresh) {
                loading = true;
                cloudService.request("entity-browse", {
                    entity: entity,
                    category: category,
                    query: search.text.trim(),
                    includeLyrics: lyricSearch,
                    offset: offset,
                    pageSize: preserveScroll ? rows.length : 200
                }, (result, failure) => {
                    if (token !== generation)
                        return;
                    loading = false;
                    if (failure) {
                        error = failure;
                        return;
                    }
                    updateRows(result.items, append, preserveScroll);
                    total = result.total || 0;
                    offset = result.limit || 0;
                    hasMore = !!result.hasMore;
                    applyIndex(result.index, false);
                    pagination.restart();
                });
                return;
            }
            if (!entityReady || refresh) {
                entityReady = false;
                loadEntity(entity, refresh);
                return;
            }
            if (append && entity.kind === "artist" && ["songs", "albums"].includes(category)) {
                const state = entityPaging[category] || {};
                loading = true;
                cloudService.request(category === "songs" ? "artist-songs-page" : "artist-albums-page", state, (result, failure) => {
                    if (token !== generation)
                        return;
                    loading = false;
                    if (failure) {
                        error = failure;
                        return;
                    }
                    warning = result.warning || "";
                    // Paging state goes back with the next request; rows do not.
                    const paging = Object.assign({}, state, result);
                    delete paging.items;
                    delete paging.warning;
                    entityPaging = Object.assign({}, entityPaging, {
                        [category]: paging
                    });
                    const combined = (entityRows[category] || []).slice(), seen = new Set(combined.map(recordKey));
                    for (const item of result.items || [])
                        if (!seen.has(recordKey(item))) {
                            combined.push(item);
                            seen.add(recordKey(item));
                        }
                    entityRows = Object.assign({}, entityRows, {
                        [category]: combined
                    });
                    renderEntity(true);
                });
                return;
            }
            renderEntity(false);
            return;
        }
        loading = true;
        cloudService.request("browse", {
            query: search.text.trim(),
            includeLyrics: lyricSearch,
            category: category,
            genreId: category === "artists" ? "" : genreId,
            genreName: category === "artists" ? "" : genreName,
            pending: pendingOnly,
            offset: offset,
            pageSize: preserveScroll ? rows.length : 200,
            cursor: cursor,
            refresh: !!refresh
        }, (result, failure) => {
            if (token !== generation)
                return;
            loading = false;
            if (failure) {
                error = failure;
                if (section === "library") {
                    indexStatus();
                    observeFiles();
                }
                return;
            }
            applyIndex(result.index, false);
            updateRows(result.items, append, preserveScroll);
            total = result.total === undefined ? rows.length : result.total;
            offset = result.limit || 0;
            cursor = result.cursor || "";
            hasMore = !!result.hasMore;
            warning = result.warning || "";
            pagination.restart();
            if (needsBrowse)
                Qt.callLater(() => browse(false, false, true));
        });
    }
    function maybeLoadMore() {
        if (active && !loading && hasMore && !error && list.contentY + list.height >= list.contentHeight - 280)
            browse(true);
    }
    function snapshot() {
        return {
            category: category,
            genreId: genreId,
            genreName: genreName,
            pending: pendingOnly,
            query: search.text,
            searchOpen: searchOpen,
            filtersOpen: filtersOpen,
            entity: entity,
            entityRows: entityRows,
            entityPaging: entityPaging,
            history: history,
            entityReady: entityReady,
            warning: warning,
            rows: rows.slice(),
            offset: offset,
            cursor: cursor,
            hasMore: hasMore,
            currentIndex: list.currentIndex,
            scroll: list.contentY,
            total: total,
            genres: genres,
            needsBrowse: searchDelay.running || (loading && !appending) || needsBrowse
        };
    }
    function changeSection(value, deferBrowse) {
        if (value === section)
            return;
        viewStates = Object.assign({}, viewStates, {
            [section]: snapshot()
        });
        searchDelay.stop();
        ++generation;
        loading = false;
        genresLoading = false;
        genres = [];
        closeMenus();
        section = value;
        restoringView = true;
        const defaults = externalCatalogue ? {
            searchOpen: !!catalogueId
        } : savedViews[value] || {};
        const view = viewStates[value] || defaults;
        // Only artist pages have a category selector. Old top-level settings
        // can still contain a category that the toolbar no longer offers.
        category = view.entity?.kind === "artist" ? (view.category || "songs") : "songs";
        genreId = view.genreId || "";
        genreName = view.genreName || "";
        pendingOnly = !!view.pending;
        search.text = view.query || "";
        searchOpen = !!view.searchOpen;
        filtersOpen = !!view.filtersOpen;
        entity = view.entity || null;
        entityReady = view.entityReady !== false;
        entityRows = view.entityRows || ({
                songs: [],
                artists: [],
                albums: []
            });
        entityPaging = view.entityPaging || ({});
        history = view.history || [];
        total = view.total || 0;
        genres = view.genres || [];
        offset = view.offset || 0;
        cursor = view.cursor || "";
        hasMore = !!view.hasMore;
        // The library may have changed since these songs were last compared.
        ownedSongs = ({});
        updateRows(view.rows || [], false);
        restoringView = false;
        error = "";
        warning = view.warning || "";
        persist();
        if (deferBrowse)
            return;
        if (!view.rows || view.needsBrowse || (newReleases && !view.rows.length))
            browse(false);
        else
            restorePosition(view);
        if (entity?.kind === "artist")
            loadArtistInfo(entity);
        else {
            ++artistGeneration;
            artistDetails = ({});
        }
        if (section === "library") {
            indexStatus();
            observeFiles();
        }
    }
    function changeCategory(value) {
        category = value;
        persist();
        browse(false);
    }
    function openArtist(song) {
        select({
            id: externalCatalogue ? "artist:" + song.artistId : (song.artistIds || [])[0] || "name:" + song.artist,
            source: song.source,
            account: song.account,
            kind: "artist",
            name: song.artistName || song.artist
        });
    }
    function openAlbum(song) {
        select({
            id: song.albumId || "name:" + song.album,
            source: song.source,
            account: song.account,
            kind: "album",
            title: song.album,
            artist: song.artist,
            cover: song.cover
        });
    }
    function renderEntity(append) {
        const query = search.text.trim().toLocaleLowerCase();
        updateRows((entityRows[category] || []).filter(item => !query || [item.title, item.name, item.artist, item.album].filter(Boolean).join(" ").toLocaleLowerCase().includes(query)), false, append);
        total = rows.length;
        hasMore = !!entityPaging[category]?.hasMore;
        pagination.restart();
    }
    function openCatalogue(item) {
        if (item.source !== "catalogue:" + catalogueId)
            return;
        const token = generation;
        error = "";
        service.request("catalogue-open", {
            providerId: catalogueId,
            itemId: item.id
        }, (_, failure) => {
            if (token === generation && failure)
                error = failure;
        });
    }
    function select(item) {
        if (item.kind === "external") {
            openCatalogue(item);
            return;
        }
        if (entity && recordKey(item) === recordKey(entity))
            return;
        if (externalCatalogue && item.source !== (listening ? audioSource : "catalogue:" + catalogueId))
            return;
        if (item.kind === "song") {
            if (playback.currentTrackKey === recordKey(item) && playback.playerProcess)
                playback.togglePause();
            else
                playCollection(item);
            return;
        }
        history = history.concat([
            {
                entity: entity,
                entityRows: entityRows,
                entityPaging: entityPaging,
                category: category,
                entityReady: entityReady,
                query: search.text,
                includeLyrics: includeLyrics,
                rows: rows.slice(),
                offset: offset,
                cursor: cursor,
                hasMore: hasMore,
                currentIndex: list.currentIndex,
                scroll: list.contentY,
                total: total,
                needsBrowse: searchDelay.running || (loading && !appending)
            }
        ]);
        entity = item;
        hasMore = false;
        entityRows = ({
                songs: [],
                artists: [],
                albums: []
            });
        entityPaging = ({});
        restoringView = true;
        search.clear();
        restoringView = false;
        category = "songs";
        searchDelay.stop();
        entityReady = false;
        loadEntity(item);
        if (item.kind === "artist")
            loadArtistInfo(item);
        else {
            ++artistGeneration;
            artistDetails = ({});
        }
    }
    function handleOpen(payload) {
        externalOpen.submit(payload);
    }
    SpaceOpenRequest {
        id: externalOpen
        active: root.active
        ready: root.initialized
        onDelivered: payload => {
            const item = payload?.item;
            if (!item?.id)
                return;
            if (item.source === "audiobooks" && item.kind === "album") {
                root.changeSection("discover", true);
                root.changeAudioSource("audiobooks", item, payload.chapter, payload.play);
                return;
            }
            if (root.audioSource && ["apple", "catalogue:youtube"].includes(item.source)) {
                root.audioSource = "";
                root.audioFavorites = false;
                root.viewStates.discover = null;
                if (root.externalCatalogue)
                    root.changeAudioSource("");
            }
            if (item.source === "apple") {
                root.changeSection("discover");
                root.entity = null;
                root.history = [];
                root.catalogueFilter = "";
                root.searchOpen = true;
                search.text = [item.title || item.name, item.artist].filter(Boolean).join(" ");
                root.browse(false);
                return;
            }
            if (item.source === "catalogue:youtube") {
                root.changeSection("discover");
                if (payload.play && item.kind === "song")
                    playback.playSongs([item], 0);
                else if (["artist", "album", "playlist"].includes(item.kind))
                    root.select(item);
                else
                    root.openCatalogue(item);
                return;
            }
            if (!["nextcloud", "music-local"].includes(item.source))
                return;
            root.changeSection("library");
            if (item.kind === "song") {
                if (payload.play)
                    playback.playSongs([item], 0);
                else
                    root.songInfo().showSong(item);
            } else
                root.select(item);
        }
    }
    function loadEntity(item, refresh, autoplay, chapter) {
        const token = ++generation;
        appending = false;
        loading = true;
        error = "";
        updateRows([], false);
        if (listening) {
            const playToken = playback.playGeneration;
            service.request("listening", {source: audioSource, item: item, refresh: !!refresh}, (result, failure) => {
                if (token !== generation)
                    return;
                loading = false;
                if (failure) {
                    error = failure;
                    return;
                }
                entityReady = true;
                entityRows = {songs: result.songs};
                entityPaging = ({});
                renderEntity(false);
                if (!rows.length) {
                    warning = "No playable recordings available.";
                    return;
                }
                if (autoplay && active && playToken === playback.playGeneration) {
                    const index = chapter ? rows.findIndex(row => row.id === chapter) : resumeIndex(rows);
                    if (index < 0)
                        error = "This chapter is no longer available.";
                    else
                        playback.playSongs(rows, index);
                }
            });
            return;
        }
        const remote = item.source === "catalogue:youtube";
        const worker = remote ? service : cloudService;
        worker.request(remote ? "catalogue-entity" : item.kind, remote ? {
            providerId: catalogueId,
            itemId: item.id
        } : {
            [item.kind]: item,
            refresh: !!refresh
        }, (result, failure) => {
            if (token !== generation)
                return;
            loading = false;
            if (failure) {
                error = failure;
                return;
            }
            applyIndex(result.index, false);
            warning = result.warning || "";
            entityReady = true;
            entity = result[item.kind] || item;
            if (remote) {
                entity = Object.assign({}, item, {
                    // Artist search and detail thumbnails can use different crops.
                    cover: item.kind === "artist" ? item.cover || result.cover || "" : result.cover || item.cover || "",
                    biography: result.biography || ""
                });
                if (item.kind === "artist") {
                    artistDetails = entity;
                    if (!result.songs.length && result.albums.length)
                        category = "albums";
                }
            }
            entityRows = ({
                    songs: result.songs || [],
                    artists: result.artists || [],
                    albums: result.albums || []
                });
            entityPaging = ({
                    songs: result.songPaging || {},
                    albums: result.albumPaging || {}
                });
            browse(false);
        });
    }
    function back() {
        ++generation;
        loading = false;
        error = "";
        if (!history.length) {
            entity = null;
            browse(false);
            return;
        }
        const previous = history[history.length - 1];
        history = history.slice(0, -1);
        entity = previous.entity;
        if (entity?.kind === "artist")
            loadArtistInfo(entity);
        else {
            ++artistGeneration;
            artistDetails = ({});
        }
        entityReady = previous.entityReady !== false;
        entityRows = previous.entityRows;
        entityPaging = previous.entityPaging;
        category = previous.category;
        restoringView = true;
        search.text = previous.query;
        restoringView = false;
        // A restored query keeps filtering, so keep it visible.
        searchOpen = searchOpen || !!previous.query;
        searchDelay.stop();
        if (previous.needsBrowse || (newReleases && !previous.rows.length) || (canSearchLyrics && search.text.trim() && previous.includeLyrics !== includeLyrics)) {
            updateRows([], false);
            browse(false);
            return;
        }
        total = previous.total || 0;
        offset = previous.offset;
        cursor = previous.cursor;
        hasMore = previous.hasMore;
        updateRows(previous.rows, false);
        restorePosition(previous);
    }
    function restorePosition(view) {
        const token = generation;
        list.currentIndex = Math.min(view.currentIndex ?? 0, rows.length - 1);
        Qt.callLater(() => {
            if (token !== generation || !active)
                return;
            list.contentY = view.scroll || 0;
            pagination.restart();
        });
    }
    function playVisible(item) {
        const songs = rows.filter(row => row.kind === "song");
        if (listening && item && audioSource === "podcasts")
            playback.playSongs([item], 0);
        else
            playback.playSongs(songs, !item && listening ? resumeIndex(songs) : Math.max(0, songs.findIndex(row => recordKey(row) === recordKey(item))));
    }
    // Queues hold the complete collection the list shows: the same entity,
    // search and (outside entities) genre and upload filters as browse().
    function playCollection(item) {
        // Playlists are loaded whole, so their filtered rows are the collection.
        if (section !== "library" || !libraryIndexed || entity?.kind === "playlist") {
            playVisible(item);
            return;
        }
        // Supersedes a song that is still opening; its late result is cleaned up.
        const token = ++playback.playGeneration;
        cloudService.request("queue", {
            entity: entity,
            query: search.text.trim(),
            includeLyrics: lyricSearch,
            genreName: entity ? "" : genreName,
            pending: !entity && pendingOnly
        }, (result, failure) => {
            if (token !== playback.playGeneration)
                return;
            const songs = result?.items || [];
            const index = item ? songs.findIndex(row => recordKey(row) === recordKey(item)) : 0;
            if (failure || !songs.length && !item) {
                playback.preparing = false;
                if (failure)
                    error = failure;
            } else if (index < 0)
                // A list that changed meanwhile still plays the song that was chosen.
                playVisible(item);
            else
                playback.playSongs(songs, index);
        });
    }
    function loadArtistInfo(item) {
        const token = ++artistGeneration;
        if (item.source === "catalogue:youtube") {
            artistDetails = item;
            return;
        }
        artistDetails = ({});
        cloudService.request("artist-info", {
            artist: item
        }, (result, failure) => {
            if (token !== artistGeneration || !entity || recordKey(entity) !== recordKey(item))
                return;
            if (!failure)
                artistDetails = result.artist || ({});
            if (failure || !artistDetails.cover || !artistDetails.biography)
                service.request("artist-info", {
                    artist: {
                        kind: "artist",
                        name: item.name
                    }
                }, (extra, error) => {
                    if (token !== artistGeneration || error || !extra?.available)
                        return;
                    artistDetails = Object.assign({}, artistDetails, {
                        cover: artistDetails.cover || extra.artist.cover,
                        biography: artistDetails.biography || extra.artist.biography,
                        editorialNotes: artistDetails.editorialNotes || extra.artist.editorialNotes
                    });
                });
        });
    }
    function download(item, button) {
        if (item.source === "catalogue:youtube" && item.kind === "song") {
            const token = ++formatRequest;
            loadingFormats = true;
            error = "";
            service.request("download-formats", {
                providerId: "youtube",
                verify: service.jobs.some(job => job.state === "failed" && service.jobRequests[job.job_id]?.args.item?.id === item.id),
                item: item
            }, (result, failure) => {
                if (token !== formatRequest)
                    return;
                loadingFormats = false;
                if (!button || !button.visible || !root.active || !rows.some(row => row.id === item.id))
                    return;
                if (failure) {
                    error = failure;
                    return;
                }
                downloadMenu.item = item;
                downloadMenu.options = result.formats || [];
                downloadMenu.popup(button, 0, button.height);
            });
            return;
        }
        if (item.source === "catalogue:youtube") {
            // Two jobs for one collection would save its songs twice.
            if (!service.startingJobs && !service.jobs.some(job => ["queued", "running"].includes(job.state) && service.jobRequests[job.job_id]?.args.collectionId === item.id))
                service.startJob("download_start", {
                    providerId: "youtube",
                    kind: "collection",
                    collectionId: item.id,
                    items: entityRows.songs,
                    title: "Save " + item.title
                });
            activity.showActivity();
            return;
        }
        if (["nextcloud", "music-local"].includes(item.source)) {
            const cache = songs => cacheService.startJob("file-job", {
                    action: "cache-collection",
                    songs: songs,
                    title: "Cache album"
                });
            // Before the first index, the open album already holds its songs.
            if (!libraryIndexed) {
                cache(entityRows.songs || []);
                return;
            }
            cloudService.request("queue", {
                entity: item
            }, (result, failure) => {
                if (failure)
                    error = failure;
                else
                    cache(result.items || []);
            });
            return;
        }
    }
    function startDownload(item, format) {
        service.startJob("download_start", {
            providerId: "youtube",
            kind: "track",
            item: item,
            formatId: format.id,
            title: "Save " + item.title + " · " + format.name
        });
        activity.showActivity();
    }
    Menu {
        id: downloadMenu
        objectName: "musicDownloadMenu"
        property var item
        property var options: []
        Instantiator {
            model: downloadMenu.options
            delegate: MenuItem {
                required property var modelData
                required property int index
                text: modelData.name + (modelData.size ? " · " + (modelData.size / 1048576).toFixed(1) + " MB" : "") + (index ? "" : " · Best")
                onTriggered: root.startDownload(downloadMenu.item, modelData)
            }
            onObjectAdded: (index, object) => downloadMenu.insertItem(index, object)
            onObjectRemoved: (index, object) => downloadMenu.removeItem(object)
        }
    }
    function closeMenus() {
        downloadMenu.close();
        genreMenu.close();
        ++formatRequest;
        loadingFormats = false;
        catalogueFilterChoice.popup.close();
        audioChoice.popup.close();
        picker.close();
    }
    function dismissTransient() {
        if (info?.visible) {
            info.dismissTransient();
            return true;
        }
        if (activity.visible) {
            activity.close();
            return true;
        }
        if (downloadMenu.visible || genreMenu.visible || audioChoice.popup.visible || catalogueFilterChoice.popup.visible || picker.visible) {
            closeMenus();
            return true;
        }
        // Filters are hidden inside an entity; Escape goes back instead.
        if (filtersOpen && !entity) {
            filtersOpen = false;
            return true;
        }
        if (search.text) {
            search.clear();
            return true;
        }
        if (searchOpen) {
            searchOpen = false;
            return true;
        }
        if (entity) {
            back();
            return true;
        }
        return false;
    }
    onActiveChanged: {
        if (!active) {
            if (searchDelay.running)
                needsBrowse = true;
            searchDelay.stop();
            pagination.stop();
            closeMenus();
            info?.close();
            activity.close();
        } else if (initialized) {
            if (needsBrowse)
                browse(false);
            pagination.restart();
            refreshLocal();
            observeFiles();
            if (section === "library")
                indexStatus();
            Qt.callLater(activate);
        }
    }
    Component.onCompleted: initialize()
    Timer {
        id: searchDelay
        // Only local index reads and already loaded entity rows get a short delay.
        interval: root.entity ? (root.entityReady ? 110 : 300) : root.section === "library" && root.libraryIndexed && root.category !== "playlists" ? 130 : 300
        onTriggered: root.browse(false)
    }

    Timer {
        objectName: "musicFolderTimer"
        interval: 5000
        repeat: true
        running: root.active && root.section === "library"
        onTriggered: root.observeFiles()
    }
    Timer {
        id: pagination
        interval: 120
        onTriggered: {
            root.maybeLoadMore();
            root.refreshLocal();
        }
    }
    Timer {
        id: coverScrollDelay
        property bool waiting: false
        interval: 150
        onTriggered: waiting = false
    }
    Timer {
        objectName: "musicIndexTimer"
        interval: root.libraryIndexing ? 800 : 60000
        repeat: true
        running: root.active && root.section === "library"
        onTriggered: root.indexStatus()
    }

    RowLayout {
        objectName: "musicToolbar"
        parent: root.toolbarTarget || root
        width: parent.width
        height: root.toolbarHeight
        visible: root.active
        spacing: 8
        MovieIconButton {
            toolbar: true
            visible: !!root.entity
            iconName: "arrow-left"
            text: "Back to music"
            onClicked: root.back()
        }
        MovieTab {
            id: libraryTab
            objectName: "musicLibraryTab"
            text: "My Library"
            iconName: "music"
            highlighted: root.section === "library"
            onClicked: root.changeSection("library")
        }
        MovieTab {
            id: browseTab
            objectName: "musicDiscoverTab"
            text: "Browse"
            iconName: "globe"
            highlighted: root.section === "discover"
            onClicked: root.changeSection("discover")
        }

        MovieText {
            text: (root.total || root.rows.length).toLocaleString()
            color: MovieStyle.muted
        }
        Item {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
        }
        MovieButton {
            id: genreButton
            visible: root.filtersOpen && !root.entity
            text: root.genreName || "All genres"
            iconName: "music"
            Layout.maximumWidth: 180
            onClicked: {
                root.loadGenres();
                genreMenu.visible ? genreMenu.close() : genreMenu.open();
            }
            RadioUi.FilterMenu {
                id: genreMenu
                y: genreButton.height + 4
                width: Math.min(320, root.width)
                height: Math.min(420, root.height)
                x: Math.min(0, (root.toolbarTarget || root).width - genreButton.mapToItem(root.toolbarTarget || root, 0, 0).x - width)
                options: [
                    {
                        id: "",
                        name: "All genres"
                    }
                ].concat(root.genres)
                selectedNames: [genreButton.text]
                placeholder: "Search genres…"
                onChosen: name => {
                    const item = options.find(value => value.name === name);
                    root.genreId = item?.id || "";
                    root.genreName = root.genreId ? name : "";
                    close();
                    root.persist();
                    root.browse(false);
                }
            }
        }
        MovieButton {
            id: artistPicker
            objectName: "musicArtists"
            visible: !root.entity && root.filtersOpen
            text: "Artists"
            onClicked: {
                picker.parent = artistPicker;
                picker.show("artists");
            }
        }
        MovieButton {
            id: albumPicker
            objectName: "musicAlbums"
            visible: !root.entity && root.filtersOpen
            text: "Albums"
            onClicked: {
                picker.parent = albumPicker;
                picker.show("albums");
            }
        }
        MovieButton {
            id: playlistPicker
            objectName: "musicPlaylists"
            visible: !root.entity && root.filtersOpen
            text: "Playlists"
            onClicked: {
                picker.parent = playlistPicker;
                picker.show("playlists");
            }
        }
        MovieChoice {
            id: audioChoice
            objectName: "musicBrowseSource"
            visible: root.externalCatalogue
            Layout.preferredWidth: 175
            model: root.sourceNames
            currentIndex: root.audioSources.indexOf(root.audioSource)
            Accessible.name: "Browse source"
            onActivated: index => root.changeAudioSource(root.audioSources[index])
        }
        MovieIconButton {
            objectName: "listeningFavorites"
            visible: root.listening && !root.entity
            favoriteControl: true
            favorite: root.audioFavorites
            text: root.audioFavorites ? "Show all recordings" : "Show favorites"
            onClicked: {
                root.audioFavorites = !root.audioFavorites;
                root.browse(false);
            }
        }
        MovieChoice {
            id: catalogueFilterChoice
            objectName: "musicCatalogueFilter"
            visible: root.catalogueRoot && !root.listening && root.searchOpen && root.catalogueFilters.length > 0
            Layout.preferredWidth: 140
            model: ["All"].concat(root.catalogueFilters)
            currentIndex: root.catalogueFilters.indexOf(root.catalogueFilter) + 1
            Accessible.name: "Catalogue filter"
            onActivated: index => {
                const selected = root.catalogueFilters[index - 1] || "";
                if (selected === root.catalogueFilter)
                    return;
                root.catalogueFilter = selected;
                if (!search.text.trim()) {
                    root.searchOpen = true;
                    search.forceActiveFocus();
                    return;
                }
                root.clearCatalogueSearch();
                root.browse(false);
            }
        }
        MovieInput {
            id: search
            clearable: true
            objectName: "musicSearch"
            visible: root.searchOpen
            Layout.preferredWidth: Math.min(280, root.width * 0.23)
            Layout.minimumWidth: 90
            placeholderText: root.catalogueRoot ? "Search " + root.catalogueName + "…" : root.canSearchLyrics ? (root.lyricSearch ? "Search songs or lyrics…" : "Search songs…") : root.entity ? "Search this " + root.entity.kind + "…" : root.section === "library" ? "Search My Library…" : "Search music…"
            Accessible.name: "Search music"
            onTextChanged: if (root.initialized && !root.restoringView) {
                if (root.catalogueRoot) {
                    root.clearCatalogueSearch();
                    if (!text.trim())
                        root.browse(false);
                } else if (root.active)
                    searchDelay.restart();
                else
                    root.needsBrowse = true;
            }
            onAccepted: root.browse(false)
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicSearchLyrics"
            visible: root.searchOpen && root.canSearchLyrics
            enabled: root.initialized
            iconName: "file-text"
            text: "Include lyrics in search"
            checkable: true
            checked: root.includeLyrics
            onClicked: {
                root.includeLyrics = checked;
                root.persist();
                if (search.text.trim())
                    root.browse(false);
            }
        }
        Item {
            Layout.preferredWidth: 28
            Layout.preferredHeight: 28
            ActivityIndicator {
                anchors.fill: parent
                active: root.active
                spinnerName: "musicLoadingIndicator"
                jobs: service.jobs.concat(cacheService.jobs)
                tasks: [task(root.loadingFormats, "formats", "Loading audio formats…"), task(root.startingRadio, "radio", "Starting radio…"), task(root.loading, "browse", root.newReleases ? "Loading music…" : root.catalogueRoot ? "Searching " + root.catalogueName + "…" : "Loading music…"), task(root.section === "library" && !!root.libraryIndexMessage, "index", root.libraryIndexMessage), task(root.genresLoading, "genres", "Loading genres…"), task(service.startingJobs + cacheService.startingJobs > 0, "queue", "Queuing operation…"), task(!!root.info?.lookingUp, "lyrics", "Finding lyrics…"), task(!!root.info?.reading, "song", "Loading song details…"), task(playback.preparing, "player", playback.playMessage || "Opening player…")]
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicSearchButton"
            iconName: "search"
            text: "Search music"
            highlighted: root.searchOpen
            onClicked: {
                root.searchOpen = !root.searchOpen;
                if (root.searchOpen)
                    search.forceActiveFocus();
                else
                    search.clear();
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicFilters"
            visible: !root.entity && !root.externalCatalogue
            iconName: "sliders-horizontal"
            text: "Music filters"
            highlighted: root.filtersOpen || !!root.genreId
            onClicked: {
                root.filtersOpen = !root.filtersOpen;
                if (root.filtersOpen)
                    root.loadGenres();
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicRefresh"
            iconName: "refresh-cw"
            text: "Refresh music"
            enabled: !root.loading
            onClicked: root.initialized ? root.browse(false, true) : root.initialize()
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicPendingFilter"
            visible: root.section === "library" && !root.entity
            iconName: "upload"
            text: "Not uploaded"
            highlighted: root.pendingOnly
            onClicked: {
                root.pendingOnly = !root.pendingOnly;
                root.browse(false);
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicLayoutToggle"
            enabled: root.initialized
            iconName: root.compactRows ? "panels-top-left" : "list"
            text: root.compactRows ? "Show two-line entries" : "Show single-line entries"
            onClicked: {
                root.compactRows = !root.compactRows;
                root.persist();
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "musicNotificationsButton"
            iconName: "bell"
            text: "Notifications"
            highlighted: activity.activeCount > 0
            onClicked: activity.visible ? activity.close() : activity.showActivity()
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 12
        RowLayout {
            id: messageRow
            readonly property string message: [root.error, root.saveError, root.warning, root.section === "library" ? root.libraryWarning : "", root.lyricSearch && search.text.trim() ? root.lyricsWarning : ""].filter(Boolean).join("\n")
            visible: !!message
            Layout.fillWidth: true
            MovieText {
                objectName: "musicMessage"
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: MovieStyle.danger
                text: messageRow.message
            }
            MovieButton {
                text: "Retry"
                visible: !!root.error
                enabled: !root.loading
                onClicked: root.initialized ? root.browse(false, true) : root.initialize()
            }
        }
        MovieText {
            objectName: "musicNewReleases"
            visible: root.newReleases && !!root.catalogueId || root.listening && root.catalogueRoot
            text: root.listening ? (root.audioFavorites ? "Favorites" : root.catalogueName) : root.catalogueId === "youtube" && discovery.playlistId ? discovery.playlistTitle : "New releases"
            font.bold: true
            font.pixelSize: MovieStyle.fontSize * 1.4
        }
        MovieButton {
            visible: root.newReleases && root.catalogueId === "youtube" && !!discovery.playlistId
            text: "Restore new releases"
            onClicked: root.setHomepage(null)
        }
        RowLayout {
            visible: !!root.entity
            Layout.fillWidth: true
            MusicCover {
                objectName: "musicAlbumCover"
                visible: root.entity?.kind === "album"
                record: root.entity
                service: covers
                fetchEnabled: visible && root.active
                Layout.preferredWidth: 64
                Layout.preferredHeight: 64
            }
            MovieText {
                Layout.fillWidth: true
                text: root.entity?.title || root.entity?.name || ""
                font.bold: true
                font.pixelSize: MovieStyle.fontSize * 1.4
                elide: Text.ElideRight
            }
            MovieButton {
                visible: root.entity?.kind === "playlist" && root.entity?.source === "catalogue:youtube"
                enabled: root.entityReady
                text: discovery.playlistId === root.entity?.id ? "Restore new releases" : "Use as homepage"
                onClicked: root.setHomepage(discovery.playlistId === root.entity.id ? null : root.entity)
            }
            MovieTab {
                objectName: "musicArtistSongs"
                visible: root.entity?.kind === "artist"
                enabled: root.entityReady
                text: "Songs"
                highlighted: root.category === "songs"
                onClicked: root.changeCategory("songs")
            }
            MovieTab {
                objectName: "musicArtistAlbums"
                visible: root.entity?.kind === "artist"
                enabled: root.entityReady
                text: "Albums"
                highlighted: root.category === "albums"
                onClicked: root.changeCategory("albums")
            }
            MovieButton {
                text: root.listening && root.rows.some(row => root.resumeAt(row) > 0) ? "Resume" : "Play all"
                iconName: "play"
                enabled: root.entityReady
                onClicked: {
                    if (root.category !== "songs")
                        root.changeCategory("songs");
                    root.playCollection(null);
                }
            }
            MovieIconButton {
                objectName: "musicDownloadCollection"
                readonly property bool catalogueCollection: ["album", "playlist"].includes(root.entity?.kind) && root.entity?.source === "catalogue:youtube"
                visible: catalogueCollection ? root.selectedCatalogue?.downloadTrack === true : root.entity?.kind === "album" && root.entity?.source === "nextcloud"
                enabled: !catalogueCollection || (root.entityReady && root.entityRows.songs.length > 0)
                iconName: "download"
                text: catalogueCollection ? "Save this " + root.entity.kind + " in Music" : "Cache album in Music"
                onClicked: root.download(root.entity, this)
            }
        }
        RowLayout {
            visible: root.entity?.kind === "artist" && (!!root.artistDetails.cover || !!root.artistDetails.biography || !!root.artistDetails.editorialNotes?.standard || !!root.entity.coverPath || !!root.entity.coverArt)
            Layout.fillWidth: true
            spacing: 20
            MusicCover {
                objectName: "musicArtistCover"
                Layout.preferredWidth: 144
                Layout.preferredHeight: 144
                visible: !!root.artistDetails.cover || !!root.entity?.coverPath || !!root.entity?.coverArt
                record: root.entity
                service: covers
                previewSource: root.externalCatalogue ? "" : root.artistDetails.cover || ""
                fetchEnabled: visible && root.active
            }
            ScrollArea {
                clip: true
                Layout.fillWidth: true
                Layout.preferredHeight: 144
                contentWidth: availableWidth
                MovieText {
                    width: parent.width
                    text: root.artistDetails.biography || root.artistDetails.editorialNotes?.standard || ""
                    textFormat: root.externalCatalogue ? Text.PlainText : Text.StyledText
                    wrapMode: Text.Wrap
                    color: MovieStyle.muted
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            height: 1
            color: MovieStyle.border
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            ListView {
                id: list
                reuseItems: true
                objectName: "musicList"
                anchors.fill: parent
                clip: true
                spacing: 2
                model: catalogue
                activeFocusOnTab: true
                keyNavigationEnabled: true
                keyNavigationWraps: false
                // WheelScroll writes contentY every frame. Debounce ordinary
                // jumps here and schedule wheel work once when the glide ends.
                onContentYChanged: if (root.active && !listWheel.stepping)
                    settleViewport(150)
                function settleViewport(delay) {
                    coverScrollDelay.waiting = true;
                    coverScrollDelay.interval = delay;
                    coverScrollDelay.restart();
                    pagination.restart();
                }
                onHeightChanged: if (root.active)
                    pagination.restart()
                Keys.onReturnPressed: if (currentItem)
                    root.select(currentItem.record)
                Keys.onEnterPressed: if (currentItem)
                    root.select(currentItem.record)
                Keys.onSpacePressed: playback.togglePause()
                delegate: Rectangle {
                    id: row
                    property bool pooled: false
                    ListView.onPooled: pooled = true
                    ListView.onReused: pooled = false
                    required property string payload
                    required property int index
                    readonly property var record: JSON.parse(payload)
                    readonly property bool linkArtist: !root.listening && !!record.artist && (!fromCatalogue || !!record.artistId)
                    readonly property bool linkAlbum: !!record.album && (!fromCatalogue || !!record.albumId) && (!root.entity || record.albumId !== root.entity.id)
                    readonly property bool fromCatalogue: record.source?.startsWith("catalogue:") ?? false
                    readonly property bool catalogueSong: fromCatalogue && record.kind === "song"
                    readonly property string officialVideo: catalogueSong ? (record.officialVideo || root.videoResults[record.id] || "") : ""
                    Timer {
                        interval: 180
                        running: !row.pooled && row.catalogueSong && root.active && !list.moving && !coverScrollDelay.waiting && !row.officialVideo && root.videoResults[row.record.id] === undefined && (hover.containsMouse || (list.activeFocus && list.currentIndex === row.index))
                        onTriggered: root.checkVideo(row.record)
                    }
                    readonly property bool playing: playback.currentTrackKey === root.recordKey(record)
                    width: list.width
                    height: root.compactRows ? MovieStyle.controlHeight + 8 : Math.max(80, details.implicitHeight + 24)
                    radius: 6
                    color: playing ? MovieStyle.accentSurface : hover.containsMouse ? "#18ffffff" : "transparent"
                    border.width: list.activeFocus && list.currentIndex === index ? 1 : 0
                    border.color: MovieStyle.accent
                    MouseArea {
                        id: hover
                        anchors.fill: parent
                        hoverEnabled: true
                        onClicked: {
                            if (["artist", "album", "playlist"].includes(row.record.kind)) {
                                root.select(row.record);
                                return;
                            }
                            list.currentIndex = row.index;
                            list.forceActiveFocus();
                        }
                        onDoubleClicked: if (row.record.kind === "song" || row.record.kind === "external")
                            root.select(row.record)
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: 12
                        anchors.topMargin: root.compactRows ? 4 : 12
                        anchors.bottomMargin: anchors.topMargin
                        spacing: 12
                        MovieIconButton {
                            visible: row.record.kind !== "external"
                            objectName: "musicPlay:" + row.index
                            iconName: row.record.kind !== "song" ? "chevron-right" : row.playing && playback.playerProcess && !playback.playerPaused ? "pause" : "play"
                            text: (row.record.kind === "song" ? "Play " : "Browse ") + (row.record.title || row.record.name)
                            onClicked: root.select(row.record)
                        }
                        MusicCover {
                            objectName: "musicCover:" + row.index
                            visible: !root.compactRows && (!row.fromCatalogue || !!row.record.cover)
                            Layout.preferredWidth: 56
                            Layout.preferredHeight: 56
                            record: row.record
                            service: covers
                            fetchEnabled: !row.pooled && visible && root.active && !list.moving && !coverScrollDelay.waiting && row.y + row.height >= list.contentY && row.y <= list.contentY + list.height
                        }
                        GridLayout {
                            id: details
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Layout.preferredWidth: 0
                            Layout.maximumWidth: Infinity
                            columns: root.compactRows ? 2 : 1
                            rowSpacing: 5
                            columnSpacing: 12
                            MovieText {
                                objectName: "musicTitle:" + row.index
                                Layout.minimumWidth: 0
                                Layout.alignment: Qt.AlignLeft | Qt.AlignVCenter
                                Layout.fillWidth: !root.compactRows || !metadata.visible
                                Layout.maximumWidth: root.compactRows && metadata.visible ? root.width * 0.3 : Infinity
                                text: row.record.title || row.record.name || ""
                                font.bold: true
                                font.pixelSize: MovieStyle.fontSize * 1.2
                                elide: Text.ElideRight
                            }
                            RowLayout {
                                id: metadata
                                visible: !root.compactRows || !!(row.record.subtitle || row.record.artist || row.record.album || row.record.releaseDate || row.record.genres?.length)
                                Layout.minimumWidth: 0
                                Layout.maximumWidth: Infinity
                                Layout.fillWidth: true
                                spacing: 10
                                MusicLink {
                                    objectName: "musicArtist:" + row.index
                                    visible: row.linkArtist
                                    Layout.maximumWidth: Math.min(300, root.width * .25)
                                    text: row.record.artist || ""
                                    Accessible.name: "Browse artist " + text
                                    onClicked: root.openArtist(row.record)
                                }
                                MovieText {
                                    visible: row.linkArtist && row.linkAlbum
                                    text: "/"
                                    color: MovieStyle.muted
                                }
                                MusicLink {
                                    objectName: "musicAlbum:" + row.index
                                    visible: row.linkAlbum
                                    Layout.fillWidth: true
                                    text: row.record.album || ""
                                    Accessible.name: "Browse album " + text
                                    onClicked: root.openAlbum(row.record)
                                }
                                MovieText {
                                    visible: !row.linkAlbum && !!text
                                    Layout.fillWidth: true
                                    text: root.listening ? [root.resumeAt(row.record) ? "Resume at " + root.timeLabel(root.resumeAt(row.record)) : "", row.record.subtitle].filter(Boolean).join("   ·   ") : row.fromCatalogue && row.linkArtist ? String(row.record.year || (!row.record.albumId && row.record.album) || "") : row.record.subtitle || row.record.releaseDate || (row.record.genres || []).join(" · ")
                                    color: MovieStyle.muted
                                    elide: Text.ElideRight
                                }
                            }
                        }
                        Item {
                            visible: row.catalogueSong
                            Layout.preferredWidth: MovieStyle.controlHeight
                            Layout.preferredHeight: MovieStyle.controlHeight
                            MovieIconButton {
                                objectName: "musicVideo:" + row.index
                                anchors.fill: parent
                                visible: !!row.officialVideo
                                iconName: "film"
                                text: "Video"
                                onClicked: playback.playSongs([Object.assign({}, row.record, {
                                        videoId: row.officialVideo,
                                        duration: 0
                                    })], 0)
                            }
                        }
                        MovieText {
                            objectName: "musicDuration:" + row.index
                            visible: row.record.kind === "song"
                            text: row.record.duration ? root.timeLabel(row.record.duration) : "—"
                            color: MovieStyle.muted
                            Layout.preferredWidth: 50
                        }
                        MovieIconButton {
                            objectName: "listeningFavorite:" + row.index
                            visible: root.listening && (row.record.kind !== "song" || row.record.source === "podcasts")
                            favoriteControl: true
                            favorite: root.marked(row.record)
                            favoriteSubject: row.record.title
                            onClicked: root.toggleStar(row.record)
                        }
                        MovieIconButton {
                            objectName: "musicInfo:" + row.index
                            visible: !root.listening && row.record.kind === "song"
                            iconName: "info"
                            text: "Song information"
                            onClicked: root.songInfo().showSong(row.record)
                        }
                        Item {
                            objectName: "musicUploadSlot:" + row.index
                            Layout.preferredWidth: 16
                            Layout.preferredHeight: 16
                            Loader {
                                anchors.fill: parent
                                active: row.catalogueSong && root.ownedSongs[row.record.id] !== undefined
                                sourceComponent: MovieIcon {
                                    id: ownedMark
                                    objectName: "musicOwned:" + row.index
                                    readonly property bool sameAlbum: !!root.ownedSongs[row.record.id]
                                    name: "check"
                                    opacity: sameAlbum ? .9 : .45
                                    Accessible.name: sameAlbum ? "In My Library" : "In My Library on another album"
                                    PassiveToolTip {
                                        target: ownedMark
                                        text: ownedMark.Accessible.name
                                    }
                                }
                            }
                            MovieIcon {
                                anchors.fill: parent
                                visible: !!row.record.notUploaded || !!row.record.pendingUpload
                                name: "upload"
                                opacity: .55
                                Accessible.name: row.record.notUploaded ? "Not uploaded" : "Local edits"
                            }
                        }
                        Item {
                            objectName: "musicDownloadSlot:" + row.index
                            Layout.preferredWidth: MovieStyle.controlHeight
                            Layout.preferredHeight: MovieStyle.controlHeight
                            MovieIconButton {
                                objectName: "musicDownload:" + row.index
                                anchors.fill: parent
                                visible: row.record.source === "nextcloud" ? !row.record.local : row.fromCatalogue && row.record.kind === "song" && root.selectedCatalogue?.downloadTrack === true
                                iconName: "download"
                                text: row.record.source === "nextcloud" ? "Cache song in Music" : "Choose audio format for " + row.record.title
                                onClicked: row.record.source === "nextcloud" ? root.fileAction("download", row.record) : root.download(row.record, this)
                            }
                        }
                    }
                }
                WheelScroll {
                    id: listWheel
                    onSteppingChanged: {
                        if (stepping) {
                            coverScrollDelay.waiting = true;
                            coverScrollDelay.stop();
                            pagination.stop();
                        } else if (root.active) {
                            list.settleViewport(50);
                        } else {
                            coverScrollDelay.waiting = false;
                        }
                    }
                    view: list
                    smoothSteps: root.active
                    wheelStep: 330
                }
                ScrollBar.vertical: MovieScrollBar {}
                footer: Item {
                    width: list.width
                    height: root.hasMore ? 24 : 0
                }
            }
            MovieText {
                anchors.centerIn: parent
                width: Math.min(500, parent.width - 40)
                visible: !root.rows.length && !root.loading && !root.error
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                color: MovieStyle.muted
                text: {
                    if (root.listening)
                        return root.audioFavorites && !root.entity ? "No matching favorites." : "No matching recordings.";
                    if (root.newReleases)
                        return "No new releases available.";
                    if (root.catalogueRoot) {
                        if (search.text.trim() && !root.catalogueQueryPending)
                            return "No results found on " + root.catalogueName + ".";
                        return "Type a query and press Enter to search " + root.catalogueName + ".";
                    }
                    return root.pendingOnly ? "No unuploaded songs match this view." : root.section === "library" ? "No music matches this library view." : "No music matches this view.";
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            height: 1
            color: MovieStyle.border
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            MovieIconButton {
                iconName: "skip-back"
                text: "Previous song"
                enabled: playback.queueSongs.length > 0
                onClicked: playback.playPrevious()
            }
            MovieIconButton {
                objectName: "musicPause"
                iconName: playback.playerProcess && !playback.playerPaused ? "pause" : "play"
                text: "Play or pause music"
                enabled: !!playback.currentTrack
                onClicked: playback.togglePause()
            }
            MovieIconButton {
                iconName: "skip-forward"
                text: "Next song"
                enabled: playback.queueSongs.length > 0
                onClicked: playback.playNext(false)
            }
            MovieIconButton {
                objectName: "musicStop"
                iconName: "square"
                text: "Stop Music"
                enabled: !!playback.currentTrack
                onClicked: playback.stopPlayback()
            }
            MusicCover {
                objectName: "musicCurrentCover"
                visible: !!playback.currentTrack
                Layout.preferredWidth: 44
                Layout.preferredHeight: 44
                Layout.minimumWidth: 44
                record: playback.currentTrack
                service: covers
                fetchEnabled: !!playback.currentTrack && playback.currentTrack.source !== "mpris-uri"
                onResolvedSourceChanged: playback.setArtwork(resolvedSource)
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 80
                spacing: 4
                MovieText {
                    Layout.fillWidth: true
                    text: playback.currentTrack ? [playback.currentTrack.title, playback.currentTrack.artist].filter(Boolean).join(" · ") : "Choose a song to start listening."
                    elide: Text.ElideRight
                    font.bold: true
                }
                MovieText {
                    Layout.fillWidth: true
                    objectName: "musicPlayerMessage"
                    visible: !!text
                    text: playback.playFailed ? playback.playMessage : playback.notice
                    elide: Text.ElideRight
                    color: playback.playFailed ? MovieStyle.danger : MovieStyle.muted
                }
            }
            MovieIconButton {
                objectName: "musicRadio"
                visible: !playback.longForm
                iconName: "antenna"
                text: "Continue with similar songs"
                enabled: !!root.catalogueId && !!playback.currentTrack?.artist && !root.startingRadio
                onClicked: root.startRadio(playback.currentTrack)
            }
            MovieIconButton {
                objectName: "musicCurrentInfo"
                visible: !playback.longForm
                iconName: "info"
                text: "Song information"
                enabled: !!playback.currentTrack && playback.currentTrack.source !== "mpris-uri"
                onClicked: root.songInfo().showSong(playback.currentTrack)
            }
            MovieText {
                text: root.timeLabel(playback.position) + " / " + root.timeLabel(playback.duration)
                color: MovieStyle.muted
            }
            MusicSlider {
                id: seekSlider
                objectName: "musicSeek"
                property real target: -1
                property real origin: 0
                Layout.preferredWidth: Math.min(220, root.width * 0.17)
                from: 0
                to: Math.max(1, playback.duration)
                stepSize: 5
                enabled: !!playback.playerProcess
                Accessible.name: "Playback position"
                // Position polls never move the handle under the pointer; a drag
                // or key press seeks once, when it ends.
                Binding on value {
                    when: !seekSlider.pressed
                    value: playback.position
                    restoreMode: Binding.RestoreNone
                }
                onMoved: {
                    target = value;
                    if (!pressed)
                        playback.seekTo(value);
                }
                onPressedChanged: {
                    if (pressed) {
                        origin = value;
                        target = -1;
                    } else if (target >= 0 && target !== origin)
                        playback.seekTo(target);
                }
            }
            MovieIconButton {
                objectName: "musicShuffle"
                visible: !playback.longForm
                iconName: "shuffle"
                text: "Shuffle"
                highlighted: playback.shuffleEnabled
                onClicked: playback.shuffleEnabled = !playback.shuffleEnabled
            }
            MovieIconButton {
                objectName: "musicRepeat"
                visible: !playback.longForm
                iconName: "repeat"
                text: "Repeat queue"
                highlighted: playback.repeatAllEnabled
                onClicked: playback.repeatAllEnabled = !playback.repeatAllEnabled
            }
            MusicSlider {
                Layout.preferredWidth: 100
                from: 0
                to: 100
                value: playback.volume
                onMoved: playback.changeVolume(value)
                Accessible.name: "Music volume"
            }
        }
    }
    function timeLabel(seconds) {
        const value = Math.max(0, Math.floor(seconds));
        return Math.floor(value / 60) + ":" + String(value % 60).padStart(2, "0");
    }
    MusicPicker {
        id: picker
        maximumWidth: root.width
        y: parent.height + 4
        x: Math.min(0, (root.toolbarTarget || root).width - parent.mapToItem(root.toolbarTarget || root, 0, 0).x - width)
        service: cloudService
        coverService: covers
        onChosen: item => root.select(item)
    }
    function songInfo() {
        infoLoader.active = true;
        return infoLoader.item;
    }
    readonly property var info: infoLoader.item
    Loader {
        id: infoLoader
        active: false
        sourceComponent: MusicInfo {
            parent: root
            files: cacheService
            catalogue: service
            coverService: covers
            radioAvailable: !!root.catalogueId
            onRadioRequested: song => root.startRadio(song)
            onCatalogueRequested: song => root.openCatalogue(song)
            onSaved: (song, result) => {
                root.observeFiles(true);
                if (result.synced)
                    cloudService.request("refresh-item", {
                        item: song,
                        action: result.action
                    }, () => root.observeFiles());
            }
        }
    }
}
