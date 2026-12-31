import "../../ui"
import "Catalogue.js" as Catalogue
import "Countries.js" as Countries
import QtCore
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell

FocusScope {
    id: root

    property bool active: false
    property var initialFocus: searchOpen ? search : gridMode ? grid : rail
    readonly property Item catalogueFocus: gridMode ? grid : rail
    readonly property list<Item> navigationTabs: [libraryTab, browseTab, favoritesTab]
    property var host
    property string kind: "movie"
    readonly property string spaceId: kind === "tv" ? "series" : "movies"
    property url backgroundImage: ""
    property Item backdropTarget: null
    property Item toolbarTarget: null
    readonly property int toolbarHeight: 46
    property var titles: []
    property bool updatingCatalogue: false
    property var selected: ({})
    property var personal: ({
            "favorite": false,
            "note": "",
            "url": ""
        })
    property var providers: []
    property var episodeProviders: []
    property var standardProviders: []
    property var standardEpisodeProviders: []
    property var animeProviders: []
    property var tmdbGenres: []
    property var animeGenres: []
    property bool animeGenresLoading: false
    property var filters: ({})
    readonly property bool animeMode: filters.genre === "Anime" && !localMode
    readonly property bool editingAnime: !localMode && genre.currentText === "Anime"
    property var seasons: []
    property var providerSeasons: []
    // The chosen season; the season picker follows it rather than owning it.
    property string season: ""
    readonly property var bookmark: kind === "tv" ? personal.bookmark : null
    readonly property var watchSources: (localFiles.length ? ["Local"] : []).concat(providers)
    readonly property var seriesLinks: kind === "tv" ? linksFor(null) : ({})
    readonly property bool canContinue: !!bookmark && (episodeFallback(bookmark) !== "" || (localFiles.length && watchIndex === 0
        ? localFiles.some(file => Number(file.season) === bookmark.season && Number(file.episode) === bookmark.number)
        : !!episodeProviders[providerIndex]))
    property string linkedSeason: ""
    property var episodes: []
    property var providerEpisodes: []
    property string episodeNext: ""
    property string nextPage: ""
    property string error: ""
    property string detailError: ""
    property bool loading: true
    property bool initialized: false
    property bool detailLoading: false
    property bool artworkLoading: false
    property bool seasonsLoading: false
    property bool personalLoading: false
    property bool filesLoading: false
    readonly property bool titleLoading: detailLoading || artworkLoading || seasonsLoading || relatedLoading || personalLoading || filesLoading || logo.loading || backdrop.loading
    property bool episodeLoading: false
    property bool playLoading: false
    property bool favorites: false
    property bool localMode: false
    property var localTitles: null
    property bool searchPending: false
    readonly property bool scanOpen: scanDialog.opened
    property alias localScan: scanPanel
    property alias scanPopup: scanDialog
    property bool reviewPending: false
    property int watchIndex: 0
    property var localFiles: []
    property string releaseToday: Qt.formatDate(new Date(), "yyyy-MM-dd")
    readonly property string releaseNote: upcomingReleaseNote()
    property var torrentEpisode: ({})
    property string subtitlePath: ""
    property bool searchOpen: false
    property bool hasTmdb: false
    readonly property string searchBy: searchOpen && !favorites && !localMode && search.text.trim() && searchMode.currentIndex > 0 ? (animeMode ? (searchMode.currentIndex === 1 ? "characters" : "staff") : (kind === "tv" || hasTmdb ? "people" : "")) : ""
    onSearchOpenChanged: if (!searchOpen)
        searchMode.currentIndex = 0
    property bool filtersOpen: false
    property int browseGeneration: 0
    property var posterAttempts: new Set()
    property bool fetchingPosters: false
    property int selectionGeneration: 0
    // Refresh supersedes only metadata hydration, not playback or tab requests.
    property int hydrationGeneration: 0
    property int hydratedSelection: 0
    property int episodeGeneration: 0
    property int relatedGeneration: 0
    property bool relatedLoading: false
    property int collectionsGeneration: 0
    property var collectionSections: []
    property bool collectionsLoading: false
    property bool collectionsLoaded: false
    property string collectionsError: ""
    property string linkedTitleId: ""
    property int linkedSelectionGeneration: -1
    property string tab: "overview"
    property var links: []
    property string spoiler: ""
    property var personDetails: ({})
    property string personRole: "All"
    property int personGeneration: 0
    readonly property var personCredits: (personDetails.credits || []).filter(t => {
        return t.malId || t.kind === kind;
    })
    readonly property var personRoles: ["All"].concat(Array.from(new Set(personCredits.reduce((roles, t) => {
        return roles.concat(t.roles || []);
    }, []))).sort())
    property bool extraLoading: false
    property int extraGeneration: 0
    readonly property bool tabLoading: {
        switch (tab) {
        case "overview":
        case "cast":
            return detailLoading || artworkLoading;
        case "collections":
            return collectionsLoading;
        case "watch":
        case "spoilers":
        case "person":
            return extraLoading;
        case "episodes":
            return episodeLoading;
        case "torrent":
            return torrentPanel.connectionLoading || torrentPanel.searching || torrentPanel.extraSearching || torrentPanel.reviewLoading || torrentPanel.moreLoading;
        case "subtitles":
            return subtitlePanel.loading || subtitlePanel.searching || subtitlePanel.moreLoading || subtitlePanel.changing || subtitlePanel.generating;
        default:
            return false;
        }
    }
    readonly property bool busy: loading || titleLoading || tabLoading || playLoading || animeGenresLoading || localService.pendingDownloads > 0 || localService.pendingChanges > 0 || (scanPanel.scanning || scanPanel.matching || scanPanel.importing)
    property bool gridMode: false
    // The provider the watch button shows (Local comes first while files exist).
    readonly property int providerIndex: Math.max(0, watchIndex - (localFiles.length ? 1 : 0))
    property int trailerIndex: 0
    property bool artworkReady: false
    readonly property var trailers: selected.trailers || []
    readonly property var cast: selected.cast || []
    readonly property var directors: uniquePeople(cast.filter(p => {
        return ["director", "co-director", "creator", "series director"].includes((p.job || p.role || "").toLowerCase());
    }))
    readonly property var writers: uniquePeople(cast.filter(p => {
        return ["writer", "screenplay", "story", "teleplay", "novel", "characters", "original story", "comic book"].includes((p.job || p.role || "").toLowerCase());
    }))
    readonly property var stars: cast.filter(p => {
        return p.department === "Acting" || (!p.department && !/director|writer|screenplay|creator/i.test(p.role || ""));
    }).slice(0, 6)

    function fontSize(value) {
        return Math.round(value * MovieStyle.fontSize / 14);
    }

    function upcomingReleaseNote() {
        if (kind !== "movie" || !selected.id || localFiles.length || filesLoading)
            return "";

        const dates = selected.releaseDates || {};
        if (dates.home && dates.home <= releaseToday)
            return "";

        function label(day) {
            const parts = day.split("-").map(Number);
            return Qt.formatDate(new Date(parts[0], parts[1] - 1, parts[2]), "d MMMM yyyy");
        }
        const notes = [];
        if (dates.theatrical && dates.theatrical > releaseToday)
            notes.push("Expected theatrical release: " + label(dates.theatrical));
        else if (dates.home && dates.theatrical)
            notes.push("Released theatrically");

        if (dates.home && dates.home > releaseToday)
            notes.push("Expected home release: " + label(dates.home));
        if (!notes.length && dates.first && dates.first > releaseToday)
            notes.push("Expected release: " + label(dates.first));

        return notes.join(" · ");
    }

    function updateCatalogue(items, append) {
        updatingCatalogue = true;
        titles = Catalogue.update(catalogue, titles, items, append);
        updatingCatalogue = false;
    }

    function refreshLocalLibrary() {
        if (selected.id) {
            const selection = selectionGeneration;
            service.fetch("local_files", {
                "title": selected
            }, (result, failure) => {
                if (selection !== selectionGeneration || failure)
                    return;

                applyLocalFiles(result);
            });
        }
        if (localMode)
            browse(false);
    }

    // Imports and deletions can add or remove the selected title's files.
    function applyLocalFiles(files) {
        const hadFiles = localFiles.length > 0;
        localFiles = files;
        // The first watch option is Local only while files exist.
        if (hadFiles !== files.length > 0)
            watchIndex = 0;

        if (!files.length && tab === "subtitles")
            tab = "overview";

        if (kind === "tv") {
            updateSeasons();
            if (tab === "episodes")
                updateEpisodes();
        }
    }

    function sameTitle(a, b) {
        return !!(a.id && b.id && (a.id === b.id || (a.imdbId && a.imdbId === b.imdbId) || (a.tmdbId && a.kind === b.kind && a.tmdbId === b.tmdbId)));
    }

    function dismissTransient() {
        function closePopup(item) {
            if (item.popup && item.popup.visible) {
                item.popup.close();
                return true;
            }
            if (item !== root && item.dismissTransient && item.dismissTransient())
                return true;

            for (const child of item.children || [])
                if (closePopup(child)) {
                    return true;
                }
            return false;
        }

        if (linkPanel.visible) {
            linkPanel.close();
            return true;
        }
        if (gallery.visible) {
            gallery.close();
            return true;
        }
        if (closePopup(toolbar) || closePopup(root))
            return true;

        if (scanOpen) {
            scanDialog.close();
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
        if (filtersOpen) {
            filtersOpen = false;
            return true;
        }
        return false;
    }

    function openUrl(url) {
        Browser.open(url, kind === "tv" ? "series" : "movies", "", host);
    }

    // Seasons are strings in viewing order with Specials (season 0) last, so the
    // default is the first real season. The chosen season survives list changes.
    function setSeasons(values) {
        const rank = value => {
            return Number(value) > 0 ? Number(value) : Infinity;
        };
        const next = Array.from(new Set(values.map(String))).sort((a, b) => {
            return rank(a) - rank(b);
        });
        if (JSON.stringify(next) !== JSON.stringify(seasons))
            seasons = next;

        if (linkedSeason && next.includes(linkedSeason)) {
            season = linkedSeason;
            linkedSeason = "";
        } else if (!next.includes(season))
            season = next.length ? next[0] : "";
    }

    function updateSeasons() {
        const local = localFiles.map(file => file.season);
        setSeasons(localMode ? providerSeasons.concat(local) : providerSeasons.length ? providerSeasons : local);
    }

    // Every per-title request checks selectionGeneration, so bumping it
    // abandons them all; their loading flags must be cleared here too.
    function resetSelection(title) {
        linkPanel.close();
        ++selectionGeneration;
        externalPlay.payload = null;
        selectionDelay.stop();
        linkedTitleId = "";
        linkedSeason = "";
        selected = title;
        backgroundImage = title.backdrop || "";
        artworkReady = false;
        trailerIndex = 0;
        watchIndex = 0;
        tab = "overview";
        detailError = "";
        personal = ({
                "favorite": false,
                "note": "",
                "url": ""
            });
        localFiles = [];
        torrentEpisode = ({});
        subtitlePath = "";
        seasons = [];
        providerSeasons = [];
        season = "";
        episodes = [];
        providerEpisodes = [];
        episodeCatalogue.clear();
        episodeNext = "";
        links = [];
        spoiler = "";
        collectionSections = [];
        collectionsLoaded = false;
        collectionsError = "";
        detailLoading = false;
        artworkLoading = false;
        seasonsLoading = false;
        personalLoading = false;
        filesLoading = false;
        episodeLoading = false;
        playLoading = false;
        relatedLoading = false;
        collectionsLoading = false;
        extraLoading = false;
    }

    function uniquePeople(people) {
        const seen = new Set();
        return people.filter(person => {
            const key = person.id || person.name;
            if (seen.has(key))
                return false;

            seen.add(key);
            return true;
        });
    }

    function genreChoices(names) {
        const choices = ["All genres"].concat(names);
        const animation = choices.indexOf("Animation");
        choices.splice(animation < 0 ? 1 : animation + 1, 0, "Anime");
        return choices;
    }

    function requestAnimeGenres() {
        if (animeGenres.length || animeGenresLoading)
            return;

        animeGenresLoading = true;
        service.fetch("anime_genres", {}, (result, failure) => {
            animeGenresLoading = false;
            if (!failure && result)
                animeGenres = result;
        });
    }

    function activate() {
        (gridMode ? grid : rail).forceActiveFocus();
    }

    function maybeLoadMore() {
        if (!active)
            return;

        if (localMode) {
            loadLocalPosters();
            return;
        }
        if (searchDelay.running || loading || error || !nextPage || favorites)
            return;

        const nearEnd = gridMode ? grid.contentY + grid.height >= grid.contentHeight - grid.cellHeight * 2 : (rail.contentX > rail.originX || rail.currentIndex >= titles.length - 5) && rail.contentX + rail.width >= rail.contentWidth - rail.width * 0.5;
        if ((gridMode && !searchBy && titles.length < 60) || nearEnd)
            browse(true);
    }

    function keepLinkedSelection() {
        // Details can replace a TMDB ID with its canonical IMDb ID. The
        // selection, rather than either provider's ID, owns the open request.
        return !!linkedTitleId && linkedSelectionGeneration === selectionGeneration;
    }

    function releaseLinkedSelection(event) {
        if ([Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp, Qt.Key_PageDown].includes(event.key))
            linkedTitleId = "";

        event.accepted = false;
    }

    function filteredLocalTitles(items) {
        const query = search.text.trim().toLowerCase();
        const f = filters;
        function number(item, field) {
            const value = item[field];
            if (value === undefined || value === null || value === "")
                return null;
            const parsed = Number(field === "year" ? String(value).slice(0, 4) : value);
            return Number.isFinite(parsed) ? parsed : null;
        }
        function bound(item, field, limit, minimum) {
            if (!limit)
                return true;
            const value = number(item, field);
            return value !== null && (minimum ? value >= Number(limit) : value <= Number(limit));
        }
        const country = Countries.options.find(option => option.code === f.country);
        const values = items.filter(item => {
            const genres = item.genres || [];
            const genreMatches = !f.genre || genres.includes(f.genre) || f.genre === "Anime" && String(item.id).startsWith("mal:");
            const countryMatches = !f.country || (item.countries || []).some(value => {
                const names = typeof value === "string" ? [value] : [value.code, value.iso_3166_1, value.name];
                return names.some(name => name && [f.country, country?.name].some(wanted => wanted && String(name).toLowerCase() === wanted.toLowerCase()));
            });
            return (!query || item.title.toLowerCase().includes(query)) && genreMatches && countryMatches && bound(item, "year", f.minYear, true) && bound(item, "year", f.maxYear, false) && bound(item, "rating", f.rating, true) && bound(item, "votes", f.votes, true);
        });
        const field = ({
                popular: "popularity",
                rating: "rating",
                votes: "votes",
                newest: "year",
                oldest: "year"
            })[f.sort];
        if (field)
            values.sort((a, b) => {
                const left = number(a, field), right = number(b, field);
                if (left === null || right === null)
                    return left === right ? 0 : left === null ? 1 : -1;
                return f.sort === "oldest" ? left - right : right - left;
            });
        return values;
    }

    function applySearch() {
        searchDelay.stop();
        searchPending = false;
        if (!localMode || !localTitles) {
            // An outstanding library read applies the latest text on completion.
            if (!localMode || !loading)
                browse(false);
            return;
        }
        linkedTitleId = "";
        showLocalTitles(localTitles);
    }

    function showLocalTitles(items) {
        searchDelay.stop();
        searchPending = false;
        localTitles = active ? items : null;
        updateCatalogue(filteredLocalTitles(items), false);
        if (titles.length) {
            if (!keepLinkedSelection() && !titles.some(t => sameTitle(t, selected)))
                selectTitle(titles[0]);
        } else if (!keepLinkedSelection()) {
            resetSelection({});
        }
        if (active)
            pagination.restart();
    }

    // A search can hide a poster while its request is in flight. Patch the
    // full snapshot first, then notify only affected rows in the current view.
    function updateLocalArtwork(transform) {
        const changes = new Map();
        for (const item of localTitles ?? titles) {
            const updated = transform(item);
            if (updated !== item)
                changes.set(item.id, updated);
        }
        if (!changes.size)
            return;
        if (localTitles)
            localTitles = localTitles.map(item => changes.get(item.id) ?? item);
        titles = titles.map((item, index) => {
            const updated = changes.get(item.id);
            if (!updated)
                return item;
            catalogue.setProperty(index, "payload", JSON.stringify(updated));
            return updated;
        });
    }

    // Inspect only instantiated posters intersecting the active viewport.
    // One bounded batch at a time, even across searches and view changes.
    function loadLocalPosters() {
        if (fetchingPosters || loading || error || !titles.length)
            return;
        const view = catalogueFocus;
        const batch = [];
        for (const tile of view.contentItem.children) {
            if (!(tile instanceof Poster) || tile.pooled || !tile.visible || tile.x + tile.width <= view.contentX || tile.x >= view.contentX + view.width || tile.y + tile.height <= view.contentY || tile.y >= view.contentY + view.height)
                continue;
            const title = tile.title;
            if (!title.id || title.poster || posterAttempts.has(title.id) || sameTitle(title, selected))
                continue;
            posterAttempts.add(title.id);
            batch.push(title);
            if (batch.length === 8)
                break;
        }
        if (!batch.length)
            return;
        fetchingPosters = true;
        const generation = browseGeneration;
        service.fetch("local_posters", {
            titles: batch
        }, (posters, failure) => {
            fetchingPosters = false;
            if (generation === browseGeneration && localMode && !failure && posters?.length) {
                const byId = new Map(posters.map(item => [item.id, item.poster]));
                updateLocalArtwork(item => !item.poster && byId.has(item.id) ? Object.assign({}, item, {
                        poster: byId.get(item.id)
                    }) : item);
            }
            if (active && localMode)
                pagination.restart();
        });
    }

    function browse(append, keepSelection, refresh) {
        if (!append) {
            searchDelay.stop();
            searchPending = false;
            if (!keepSelection)
                linkedTitleId = "";
        }

        if (localMode) {
            localTitles = null;
            posterAttempts = new Set();
            const generation = ++browseGeneration;
            loading = true;
            error = "";
            nextPage = "";
            service.fetch("local_titles", {
                "kind": kind
            }, (result, failure) => {
                if (generation !== browseGeneration)
                    return;

                loading = false;
                if (failure) {
                    error = failure;
                    return;
                }
                showLocalTitles(result.items);
            });
            return;
        }
        if (append && (loading || !nextPage))
            return;

        const requestedPage = append ? nextPage : "";
        const browseFilters = searchBy ? {
            genre: animeMode ? "Anime" : "",
            searchBy: searchBy
        } : filters;
        const generation = ++browseGeneration;
        loading = true;
        error = "";
        if (!append && !refresh)
            service.fetch("snapshot", {
                "kind": kind,
                "query": search.text,
                "filters": browseFilters,
                "favorites": favorites
            }, (result, failure) => {
                if (generation !== browseGeneration || !loading || failure || !result)
                    return;

                updateCatalogue(result.items, false);
                nextPage = result.next || "";
                if (titles.length && !keepLinkedSelection() && !titles.some(t => {
                    return sameTitle(t, selected);
                }))
                    selectTitle(titles[0]);
            });

        service.fetch("browse", {
            "kind": kind,
            "query": search.text,
            "filters": browseFilters,
            "favorites": favorites,
            "page": append ? nextPage : "",
            "refresh": !!refresh
        }, (result, failure) => {
            if (generation !== browseGeneration)
                return;

            loading = false;
            if (failure) {
                error = failure;
                return;
            }
            if (result.linked) {
                const t = result.linked;
                if (t.kind === kind)
                    openTitle(t);
                else if (active && !host?.openModule(t.kind === "movie" ? "movies" : "series", {
                    title: t
                }))
                    error = "The matching Space is unavailable.";
                return;
            }
            updateCatalogue(result.items, append);
            nextPage = result.next && result.next !== requestedPage ? result.next : "";
            pagination.restart();
            if (result.warning)
                error = result.warning;

            if (!append) {
                if (titles.length) {
                    if (!keepLinkedSelection() && !titles.some(t => {
                        return sameTitle(t, selected);
                    }))
                        selectTitle(titles[0]);
                } else if (!keepLinkedSelection()) {
                    resetSelection({});
                }
            }
        });
    }

    function selectTitle(title) {
        if (sameTitle(selected, title))
            return;

        resetSelection(title);
        if (title.profile) {
            tab = "person";
            extraLoading = true;
            personDetails = ({
                    name: title.profile.name
                });
            if (active)
                selectionDelay.restart();
            return;
        }
        personalLoading = true;
        filesLoading = !animeMode;
        detailLoading = true;
        artworkLoading = !animeMode;
        seasonsLoading = kind === "tv";
        if (active && (service.hasCached("details", {
                "title": title
            }) || service.hasCached("artwork", {
                "title": title
            }))) {
            selectionDelay.stop();
            hydrateSelection();
        } else {
            selectionDelay.restart();
        }
    }

    function activateCatalogue(title, autoRepeat) {
        if (!title?.id || autoRepeat)
            return;
        selectTitle(title);
        if (!title.profile && kind === "movie" && watchButton.enabled)
            watchButton.triggered(watchButton.currentIndex);
    }

    function openTitle(title) {
        if (!title || !title.id || title.kind !== kind)
            return;

        const needsBrowse = localMode || favorites || !animeMode || !!search.text || !!filters.animeGenre || !!filters.sort || !!filters.country || !!filters.minYear || !!filters.maxYear || !!filters.rating || !!filters.votes;
        localMode = false;
        favorites = false;
        scanDialog.close();
        filters = title.id.startsWith("mal:") ? {
            genre: "Anime"
        } : ({});
        search.text = "";
        searchDelay.stop();
        selectTitle(title);
        tab = "overview";
        linkedTitleId = title.id;
        linkedSelectionGeneration = selectionGeneration;
        if (needsBrowse)
            browse(false, true);
    }

    function handleOpen(payload) {
        externalPlay.payload = null;
        externalOpen.submit(payload);
    }
    SpaceOpenRequest {
        id: externalOpen
        active: root.active
        ready: true
        onDelivered: payload => {
            if (!payload?.title?.id || payload.title.kind !== root.kind)
                return;
            root.openTitle(payload.title);
            if (payload.episode) {
                root.tab = "episodes";
                root.linkedSeason = String(payload.episode.season);
                root.season = String(payload.episode.season);
            }
            if (payload.play)
                externalPlay.submit(payload);
        }
    }
    SpaceOpenRequest {
        id: externalPlay
        active: root.active
        ready: root.initialized && !root.filesLoading
        onDelivered: payload => {
            const episode = payload.episode || null;
            const local = root.localFiles.some(file => !episode || (Number(file.season) === Number(episode.season) && Number(file.episode) === Number(episode.number)));
            root.watchIndex = 0;
            root.play(episode, !local);
        }
    }

    function openRelated(row) {
        if (!row || !row.malId)
            return;

        const request = ++relatedGeneration;
        const selection = selectionGeneration;
        relatedLoading = true;
        detailError = "";
        service.fetch("anime_entry", {
            "malId": row.malId
        }, (title, failure) => {
            if (request !== relatedGeneration || selection !== selectionGeneration)
                return;

            relatedLoading = false;
            if (failure) {
                detailError = failure;
                return;
            }
            // A page hidden while the lookup ran must not switch Spaces behind the user.
            if (title.kind === kind)
                openTitle(title);
            else if (active && (!host || !["movie", "tv"].includes(title.kind) || !host.openModule(title.kind === "movie" ? "movies" : "series", {
                    "title": title
                })))
                detailError = "The matching media module is unavailable.";
        });
    }

    function openCollections(refresh) {
        tab = "collections";
        if (!selected.id || collectionsLoading || (collectionsLoaded && !refresh))
            return;

        const generation = ++collectionsGeneration;
        const selection = selectionGeneration;
        collectionsLoading = true;
        collectionsError = "";
        service.fetch("collections", {
            "title": selected,
            "refresh": !!refresh
        }, (result, failure) => {
            if (generation !== collectionsGeneration || selection !== selectionGeneration)
                return;

            collectionsLoading = false;
            if (failure) {
                collectionsError = failure;
                return;
            }
            collectionSections = result.sections || [];
            collectionsLoaded = true;
        });
    }

    function refreshTitle() {
        ++collectionsGeneration;
        collectionsLoading = false;
        collectionsLoaded = false;
        collectionsError = "";
        selectionDelay.stop();
        detailLoading = true;
        artworkLoading = !animeMode;
        seasonsLoading = kind === "tv";
        detailError = "";
        artworkReady = false;
        hydrateSelection(true);
        if (tab === "collections")
            openCollections(true);
    }

    function hydrateSelection(refresh) {
        if (!selected.id)
            return;
        if (selected.profile) {
            hydratedSelection = selectionGeneration;
            showPerson(selected.profile);
            return;
        }

        const title = selected;
        const selection = selectionGeneration;
        const hydration = ++hydrationGeneration;
        const current = () => {
            return selection === selectionGeneration && hydration === hydrationGeneration;
        };
        hydratedSelection = selection;
        personalLoading = true;
        filesLoading = !animeMode;
        service.fetch("personal", {
            "title": title
        }, (result, failure) => {
            if (!current())
                return;

            personalLoading = false;
            if (!failure) {
                personal = result;
                if (!refresh && bookmark && !linkedSeason && tab !== "episodes") {
                    linkedSeason = String(bookmark.season);
                    updateSeasons();
                }
            }
        });
        if (!animeMode) {
            service.fetch("local_files", {
                "title": title
            }, (result, failure) => {
                if (!current())
                    return;

                filesLoading = false;
                if (!failure) {
                    applyLocalFiles(result);

                    if (kind === "tv" && result.length && tab === "episodes" && !episodes.length && !episodeLoading)
                        loadEpisodes(false);
                }
            });
        }
        service.fetch("details", {
            "title": title,
            "refresh": !!refresh
        }, (result, failure) => {
            if (!current())
                return;

            detailLoading = false;
            if (failure)
                detailError = failure;
            else
                applyDetails(result);
        });
        if (!animeMode) {
            service.fetch("artwork", {
                "title": title,
                "refresh": !!refresh
            }, (result, failure) => {
                if (!current())
                    return;

                artworkLoading = false;
                if (failure)
                    detailError = failure;

                if (!failure) {
                    const artwork = Object.assign({}, result.title);
                    // Only details own release dates; cached artwork can predate a refresh.
                    delete artwork.releaseDates;
                    applyDetails(artwork);
                    artworkReady = true;
                    if (result.warnings.length)
                        detailError = "Some extra artwork or ratings could not load. " + result.warnings.join(" ");
                }
            });
        }
        if (kind === "tv") {
            service.fetch("episodes", {
                "title": title,
                "refresh": !!refresh
            }, (result, failure) => {
                if (!current())
                    return;

                seasonsLoading = false;
                if (!failure) {
                    providerSeasons = result.seasons || [];
                    updateSeasons();
                    if (tab === "episodes")
                        loadEpisodes(false, refresh);
                } else if (!localFiles.length) {
                    detailError = failure;
                }
            });
        }
    }

    function applyDetails(result) {
        const patch = Object.assign({}, result);
        if (!backgroundImage.toString() && patch.backdrop)
            backgroundImage = patch.backdrop;
        else if (backgroundImage.toString())
            patch.backdrop = backgroundImage.toString();
        // Artwork responses own enriched fields; a slower details response must not revert them.
        if (artworkReady)
            ["backdrop", "logo", "ratings", "cast", "trailers", "screenshots"].forEach(key => {
                return delete patch[key];
            });

        selected = Object.assign({}, selected, patch);
        if (localMode && selected.id && selected.poster)
            updateLocalArtwork(item => {
                const backdrop = selected.backdrop || item.backdrop;
                if (!sameTitle(item, selected) || (item.poster === selected.poster && item.backdrop === backdrop))
                    return item;
                return Object.assign({}, item, {
                    poster: selected.poster,
                    backdrop
                });
            });
    }

    function save(values) {
        const generation = selectionGeneration;
        service.fetch("save", {
            "title": selected,
            "values": values
        }, (result, failure) => {
            if (generation !== selectionGeneration)
                return;

            if (failure)
                detailError = failure;
            else
                personal = result;
        });
    }

    function linkScope(episode) {
        return episode ? episode.season + ":" + episode.number : "series";
    }

    function linksFor(episode) {
        return personal.watchLinks?.[linkScope(episode)] || {};
    }

    function episodeFallback(episode) {
        if (!episode || episodeProviders[providerIndex] || localFiles.some(file =>
            Number(file.season) === Number(episode.season) && Number(file.episode) === Number(episode.number)))
            return "";
        return Object.keys(linksFor(episode))[0] || "";
    }

    function openWatchLink(url, episode) {
        if (episode)
            save({bookmark: {season: Number(episode.season), number: Number(episode.number)}});
        openUrl(url);
    }

    function play(episode, online) {
        const fallback = episodeFallback(episode);
        if (fallback) {
            openWatchLink(fallback, episode);
            return;
        }
        // Choose an episode first unless the chosen online provider has no episode URLs.
        if (!episode && kind === "tv" && (!watchSources.length || (online ? episodeProviders[providerIndex] : localFiles.length))) {
            tab = "episodes";
            if (!episodes.length && !episodeLoading)
                loadEpisodes(false);

            return;
        }
        const generation = selectionGeneration;
        playLoading = true;
        detailError = "";
        service.fetch("play", {
            "title": selected,
            "online": !!online,
            "provider": providerIndex,
            "season": episode ? episode.season : null,
            "episode": episode ? episode.number : null
        }, (result, failure) => {
            if (generation !== selectionGeneration)
                return;

            playLoading = false;
            if (failure)
                detailError = failure;
            else {
                if (episode && kind === "tv")
                    save({bookmark: {season: Number(episode.season), number: Number(episode.number)}});
                if (result.type === "direct")
                    External.launch(result.command, root.host);
                else
                    openUrl(result.url);
            }
        });
    }

    function loadEpisodes(append, refresh) {
        if (!selected.id || !season)
            return;

        const generation = ++episodeGeneration;
        const selection = selectionGeneration;
        episodeLoading = true;
        if (!append) {
            episodeNext = "";
            updateEpisodes();
        }
        service.fetch("episodes", {
            "title": selected,
            "season": season,
            "page": append ? episodeNext : "",
            "refresh": !!refresh
        }, (result, failure) => {
            if (selection !== selectionGeneration || generation !== episodeGeneration)
                return;

            episodeLoading = false;
            if (failure) {
                updateEpisodes(true);
                detailError = failure;
            } else {
                providerEpisodes = (append ? providerEpisodes : []).concat(result.items);
                updateEpisodes();
                episodeNext = result.next || "";
                if (bookmark && Number(season) === bookmark.season) {
                    const index = episodes.findIndex(item => Number(item.number) === bookmark.number);
                    if (index >= 0 && (!append || index >= episodes.length - result.items.length)) {
                        episodeView.currentIndex = index;
                        episodeView.positionViewAtIndex(index, ListView.Center);
                    }
                }
            }
        });
    }

    function updateEpisodes(includeLocal) {
        const chosen = Number(season);
        const rows = providerEpisodes.slice();
        if (localMode || includeLocal) {
            for (const file of localFiles.filter(file => Number(file.season) === chosen)) {
                const index = rows.findIndex(row => Number(row.season) === chosen && Number(row.number) === Number(file.episode));
                const fallback = file.episodeTitle || "Episode " + file.episode;
                if (index < 0)
                    rows.push({
                        "season": String(file.season),
                        "number": file.episode,
                        "title": fallback
                    });
                else if (!rows[index].title || /^Episode\s+\d+$/i.test(rows[index].title))
                    rows[index] = Object.assign({}, rows[index], {
                        "title": fallback
                    });
            }
            rows.sort((a, b) => Number(a.number) - Number(b.number));
        }
        episodeCatalogue.clear();
        episodes = rows;
        for (const episode of rows)
            episodeCatalogue.append({
                "payload": JSON.stringify(episode)
            });
    }

    function deleteLocal(path) {
        if (!path)
            return;

        const selection = selectionGeneration;
        localService.change("delete_local", {
            "path": path
        }, (result, failure) => {
            if (!failure)
                refreshLocalLibrary();
            else if (selection === selectionGeneration)
                detailError = failure;
        });
    }

    function showPerson(person, page = 1) {
        tab = "person";
        detailError = "";
        if (page === 1)
            personRole = "All";
        const personRequest = ++personGeneration;
        const request = ++extraGeneration;
        extraLoading = true;
        if (page === 1)
            personDetails = ({
                    "name": person.name,
                    url: person.url || ""
                });
        const generation = selectionGeneration;
        service.fetch("person", {
            "person": {
                id: person.id || "",
                name: person.name,
                url: person.url || ""
            },
            page: page
        }, (result, failure) => {
            if (generation !== selectionGeneration || personRequest !== personGeneration || request !== extraGeneration)
                return;

            extraLoading = false;
            if (failure)
                detailError = failure;
            else {
                if (page > 1) {
                    const rows = new Map(personDetails.credits.map(t => [t.id, t]));
                    for (const t of result.credits) {
                        const old = rows.get(t.id);
                        if (old) {
                            t.roles = Array.from(new Set(old.roles.concat(t.roles)));
                            t.characters = Array.from(new Set(old.characters.concat(t.characters)));
                        }
                        rows.set(t.id, t);
                    }
                    result.credits = Array.from(rows.values()).sort((a, b) => Number(b.year) - Number(a.year));
                }
                personDetails = result;
            }
        });
    }

    function extra(op) {
        tab = op;
        extraLoading = true;
        detailError = "";
        const generation = selectionGeneration;
        const request = ++extraGeneration;
        if (op === "watch")
            links = [];
        else
            spoiler = "";
        service.fetch(op, {
            "title": selected
        }, (result, failure) => {
            if (generation !== selectionGeneration || request !== extraGeneration)
                return;

            extraLoading = false;
            if (failure)
                detailError = failure;
            else if (op === "watch")
                links = result;
            else
                spoiler = result.text;
        });
    }

    // A season chosen in the picker, or replaced because the list lost it.
    onSeasonChanged: {
        ++episodeGeneration;
        providerEpisodes = [];
        episodes = [];
        episodeCatalogue.clear();
        episodeNext = "";
        episodeLoading = false;
        seasonPicker.sync();
        if (tab === "episodes")
            loadEpisodes(false);
    }
    onLocalModeChanged: {
        if (!localMode)
            localTitles = null;
        const previousSeason = season;
        updateSeasons();
        if (tab === "episodes" && season === previousSeason)
            loadEpisodes(false);
    }
    onEditingAnimeChanged: {
        if (editingAnime)
            requestAnimeGenres();
    }
    onActiveChanged: {
        if (!active) {
            torrentPanel.closeJobPanel();
            gallery.close();
            scanDialog.close();
            linkPanel.close();
            selectionDelay.stop();
            pagination.stop();
            localTitles = null;
            searchPending = searchDelay.running;
            searchDelay.stop();
        } else {
            releaseToday = Qt.formatDate(new Date(), "yyyy-MM-dd");
            if (reviewPending && localMode) {
                reviewPending = false;
                scanDialog.open();
            }
            // Resume only a hydration that hiding cancelled before it started.
            if (selected.id && hydratedSelection !== selectionGeneration)
                selectionDelay.restart();

            if (searchPending)
                searchDelay.restart();

            pagination.restart();
        }
    }
    onAnimeModeChanged: {
        searchMode.currentIndex = 0;
        ++browseGeneration;
        resetSelection({});
        updateCatalogue([], false);
        nextPage = "";
        providers = animeMode ? animeProviders : standardProviders;
        episodeProviders = animeMode ? animeProviders.map(() => {
            return true;
        }) : standardEpisodeProviders;
        if (animeMode)
            requestAnimeGenres();
    }
    onGridModeChanged: {
        activate();
        pagination.restart();
    }
    Component.onCompleted: {
        service.fetch("init", {
            "kind": kind
        }, (result, failure) => {
            if (failure) {
                error = failure;
            } else {
                standardProviders = result.providers;
                standardEpisodeProviders = result.episodeProviders || [];
                animeProviders = result.animeProviders || [];
                hasTmdb = !!result.hasTmdb;
                tmdbGenres = result.genres || [];
                providers = animeMode ? animeProviders : standardProviders;
                episodeProviders = animeMode ? animeProviders.map(() => {
                    return true;
                }) : standardEpisodeProviders;
                // INI storage returns "true"/"false" strings once read from disk.
                gridMode = String(preferences.value("catalogue/grid", false)) === "true";
            }
            initialized = true;
        });
        const generation = ++browseGeneration;
        service.fetch("local_titles", {
            "kind": kind
        }, (result, failure) => {
            if (linkedTitleId || generation !== browseGeneration)
                return;

            localMode = !failure && !!result && result.items.length > 0;
            if (localMode) {
                loading = false;
                showLocalTitles(result.items);
            } else {
                browse(false);
            }
        });
    }

    ListModel {
        id: catalogue
    }

    ListModel {
        id: episodeCatalogue
    }
    // Keep delegates and loaded textures alive: mutate rows instead of resetting a JS-array model.

    Settings {
        id: preferences

        location: "file://" + (Quickshell.env("XDG_CONFIG_HOME") || Quickshell.env("HOME") + "/.config") + "/quickshell/desktop/spaces/" + root.spaceId + "/media-ui.ini"
    }

    MediaService {
        id: service

        spaceId: root.spaceId
        onFailed: message => {
            return root.error = message;
        }
    }

    TorrentService {
        id: localService

        spaceId: root.spaceId
        objectName: "torrentService"
        monitorJobs: true
        libraryService: service
        foreground: root.active
        monitorKind: root.kind
        onFailed: message => {
            return root.detailError = message;
        }
        onLibraryChanged: root.refreshLocalLibrary()
    }

    MovieBackdrop {
        id: backdrop

        ownerKey: root.selected.id || ""
        poster: root.selected.poster || ""
        objectName: "movieBackdrop"
        gridMode: root.gridMode
        readingEdge: Math.min(0.75, (16 + Math.min(root.width * 0.7, 1000)) / Math.max(1, root.width))
        parent: root.backdropTarget || root
        anchors.fill: parent
        z: root.backdropTarget ? 0 : -1
        visible: root.active
        source: root.active ? root.backgroundImage : ""
    }

    ImageGallery {
        id: gallery

        parent: root
    }

    MovieStyle.Panel {
        id: linkPanel

        property var episode: null
        property string error: ""
        property bool pending: false
        readonly property var links: root.linksFor(episode)
        readonly property string heading: episode ? "S" + String(episode.season).padStart(2, "0") + "E" + String(episode.number).padStart(2, "0") + " · " + (episode.title || "Episode") : root.selected.title || ""

        function showFor(item) {
            episode = item;
            error = "";
            address.clear();
            linkName.clear();
            open();
        }

        function change(url, remove) {
            const generation = root.selectionGeneration;
            const change = {scope: root.linkScope(episode), url, remove, name: linkName.text};
            pending = true;
            service.fetch("save", {title: root.selected, values: {watchLink: change}}, (result, failure) => {
                pending = false;
                if (generation !== root.selectionGeneration)
                    return;
                if (!failure)
                    root.personal = result;
                if (change.scope !== root.linkScope(episode) || !visible) {
                    if (failure)
                        root.detailError = failure;
                    return;
                }
                error = failure || "";
                if (!failure && !remove)
                    close();
            });
        }

        parent: root
        objectName: "watchLinks"
        maximumPanelWidth: 510
        maximumPanelHeight: linkContents.implicitHeight + 2 * padding
        modal: true
        onOpened: address.forceActiveFocus()

        contentItem: ColumnLayout {
            id: linkContents
            spacing: 10

            RowLayout {
                MovieStyle.PanelTitle {
                    Layout.fillWidth: true
                    text: linkPanel.heading
                    elide: Text.ElideRight
                }
                MovieStyle.PanelClose {
                    text: "Close links"
                    onClicked: linkPanel.close()
                }
            }

            MovieButton {
                visible: /^https:\/\//i.test(linkPanel.episode?.catalogUrl || "")
                text: "Open catalog page"
                onClicked: {
                    linkPanel.close();
                    root.openUrl(linkPanel.episode.catalogUrl);
                }
            }

            ListView {
                id: savedLinks
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(contentHeight, 160)
                visible: count > 0
                clip: true
                model: Object.keys(linkPanel.links)
                ScrollBar.vertical: MovieScrollBar {}
                delegate: RowLayout {
                    required property string modelData
                    width: savedLinks.width
                    MovieButton {
                        Layout.fillWidth: true
                        text: linkPanel.links[parent.modelData] || ""
                        onClicked: {
                            linkPanel.close();
                            root.openWatchLink(parent.modelData, linkPanel.episode);
                        }
                    }
                    MovieIconButton {
                        iconName: "trash-2"
                        text: "Remove " + linkPanel.links[parent.modelData]
                        enabled: !linkPanel.pending
                        onClicked: linkPanel.change(parent.modelData, true)
                    }
                }
            }

            MovieInput {
                id: address
                objectName: "watchLinkAddress"
                Layout.fillWidth: true
                placeholderText: linkPanel.episode ? "Episode address (https://…)" : "Series or playlist address (https://…)"
                onAccepted: if (addLink.enabled) addLink.clicked()
            }
            MovieInput {
                id: linkName
                Layout.fillWidth: true
                placeholderText: "Name (optional)"
                onAccepted: if (addLink.enabled) addLink.clicked()
            }
            MovieText {
                Layout.fillWidth: true
                visible: !!text
                text: linkPanel.error
                wrapMode: Text.Wrap
            }
            MovieButton {
                id: addLink
                objectName: "saveWatchLink"
                primary: true
                text: linkPanel.episode ? "Add episode link" : "Add series link"
                enabled: !linkPanel.pending && !!address.text.trim()
                onClicked: linkPanel.change(address.text, false)
            }
        }
    }

    MovieStyle.Panel {
        id: scanDialog

        objectName: "libraryReview"
        parent: root
        modal: false
        dim: true
        onOpened: contentItem.forceActiveFocus()
        onClosed: root.initialFocus.forceActiveFocus()

        Overlay.modeless: Rectangle {
            color: "#b3000000"
        }

        contentItem: ColumnLayout {
            spacing: 12

            RowLayout {
                Layout.fillWidth: true

                MovieStyle.PanelTitle {
                    text: "Unidentified " + (root.kind === "tv" ? "episodes" : "movies")
                    Layout.fillWidth: true
                }

                MovieStyle.PanelClose {
                    objectName: "closeLibraryReview"
                    text: "Close library review"
                    onClicked: scanDialog.close()
                }
            }

            LocalScan {
                id: scanPanel

                objectName: "mediaScan"
                Layout.fillWidth: true
                Layout.fillHeight: true
                showStatus: false
                showLoading: false
                showScanControls: false
                service: localService
                kind: root.kind
                onImported: fromScan => {
                    if (!fromScan)
                        root.refreshLocalLibrary();

                    if (!review.length)
                        scanDialog.close();
                }
                onScanFinished: {
                    root.refreshLocalLibrary();
                    if (error) {
                        root.error = error;
                    } else if (review.length) {
                        if (root.active && root.localMode)
                            scanDialog.open();
                        else
                            root.reviewPending = true;
                    } else {
                        scanDialog.close();
                    }
                }
            }
        }
    }

    Timer {
        id: selectionDelay

        interval: 90
        onTriggered: root.hydrateSelection()
    }

    Timer {
        interval: 60000
        repeat: true
        running: root.active && !!root.releaseNote
        onTriggered: root.releaseToday = Qt.formatDate(new Date(), "yyyy-MM-dd")
    }

    Timer {
        id: pagination

        interval: 100
        onTriggered: root.maybeLoadMore()
    }

    Timer {
        id: searchDelay

        interval: root.localMode ? 80 : 350
        onTriggered: root.applySearch()
    }

    RowLayout {
        id: toolbar

        objectName: "movieToolbar"
        parent: root.toolbarTarget || root
        width: parent.width
        height: root.toolbarHeight
        visible: root.active
        spacing: 8

        MovieTab {
            id: libraryTab
            objectName: "mediaLibraryTab"
            iconName: "folder-open"
            text: "My Library"
            highlighted: root.localMode
            onClicked: {
                root.localMode = true;
                root.favorites = false;
                scanDialog.close();
                root.browse(false);
                if (root.reviewPending) {
                    root.reviewPending = false;
                    scanDialog.open();
                }
            }
        }

        MovieTab {
            id: browseTab
            objectName: "mediaBrowseTab"
            iconName: "globe"
            text: "Browse"
            highlighted: !root.localMode && !root.favorites
            onClicked: {
                root.localMode = false;
                root.favorites = false;
                scanDialog.close();
                root.browse(false);
            }
        }

        MovieTab {
            id: favoritesTab
            objectName: "mediaFavoritesTab"
            iconName: "star"
            text: "Favorites"
            highlighted: !root.localMode && root.favorites
            onClicked: {
                root.localMode = false;
                root.favorites = true;
                scanDialog.close();
                root.browse(false);
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
        }

        Flickable {
            id: inlineFilters

            objectName: "inlineFilters"
            visible: root.filtersOpen && (!root.favorites || root.localMode)
            Layout.fillWidth: true
            Layout.preferredWidth: filterFields.implicitWidth
            Layout.minimumWidth: 120
            Layout.maximumWidth: filterFields.implicitWidth
            Layout.preferredHeight: 46
            clip: true
            contentWidth: filterFields.implicitWidth
            contentHeight: height
            flickableDirection: Flickable.HorizontalFlick

            WheelScroll {
                view: inlineFilters
                orientation: Qt.Horizontal
                verticalToHorizontal: true
            }

            Row {
                id: filterFields

                spacing: 8

                MovieChoice {
                    id: genre

                    objectName: "genrePicker"
                    width: root.kind === "tv" ? 200 : 165
                    model: root.genreChoices(root.tmdbGenres)
                    Accessible.name: "Genre"
                }

                MovieChoice {
                    id: animeGenre

                    visible: root.editingAnime
                    width: 160
                    model: [
                        {
                            "id": "",
                            "name": "All anime genres"
                        }
                    ].concat(root.animeGenres)
                    textRole: "name"
                    Accessible.name: "Anime genre"
                }

                MovieChoice {
                    id: sort
                    objectName: "mediaSortPicker"

                    width: 150
                    model: root.editingAnime ? ["Default order", "Popularity", "Highest score", "Most listed", "Newest release", "Oldest release"] : ["Default order", "Popularity", "Highest rating", "Most votes", "Newest release", "Oldest release"]
                    Accessible.name: "Sort"
                }

                MovieChoice {
                    id: country

                    objectName: "countryPicker"
                    visible: !root.editingAnime
                    width: 160
                    model: Countries.options
                    textRole: "name"
                    Accessible.name: "Country"
                }

                MovieInput {
                    id: minYear

                    width: 90
                    placeholderText: "From year"

                    validator: IntValidator {
                        bottom: 1870
                        top: 2200
                    }
                }

                MovieInput {
                    id: maxYear

                    width: 90
                    placeholderText: "To year"

                    validator: IntValidator {
                        bottom: 1870
                        top: 2200
                    }
                }

                MovieInput {
                    id: rating

                    width: root.editingAnime ? 125 : 95
                    placeholderText: root.editingAnime ? "Min AniList score" : "Min rating"

                    validator: DoubleValidator {
                        bottom: 0
                        top: 10
                    }
                }

                MovieInput {
                    id: votes

                    visible: !root.editingAnime
                    width: 95
                    placeholderText: "Min votes"

                    validator: IntValidator {
                        bottom: 0
                    }
                }

                MovieButton {
                    objectName: "applyFilters"
                    text: "Apply"
                    onClicked: {
                        root.filters = {
                            "genre": genre.currentIndex ? genre.currentText : "",
                            "animeGenre": root.editingAnime && animeGenre.currentIndex ? root.animeGenres[animeGenre.currentIndex - 1].id : "",
                            "sort": ["", "popular", "rating", "votes", "newest", "oldest"][sort.currentIndex],
                            "country": root.editingAnime ? "" : Countries.options[country.currentIndex].code,
                            "minYear": minYear.text,
                            "maxYear": maxYear.text,
                            "rating": rating.text,
                            "votes": root.editingAnime ? "" : votes.text
                        };
                        root.applySearch();
                    }
                }

                MovieButton {
                    objectName: "resetFilters"
                    text: "Reset"
                    onClicked: {
                        genre.currentIndex = 0;
                        animeGenre.currentIndex = 0;
                        sort.currentIndex = 0;
                        country.currentIndex = 0;
                        minYear.clear();
                        maxYear.clear();
                        rating.clear();
                        votes.clear();
                        root.filters = ({});
                        root.applySearch();
                    }
                }
            }

            ScrollBar.horizontal: MovieScrollBar {}
        }

        MovieChoice {
            id: searchMode
            objectName: "mediaSearchBy"
            Accessible.name: "Search by"
            visible: root.searchOpen && !root.favorites && !root.localMode && (root.animeMode || root.kind === "tv" || root.hasTmdb)
            Layout.preferredWidth: 145
            model: root.animeMode ? ["Title", "Characters", "Staff"] : ["Title", "People"]
            onActivated: {
                searchDelay.stop();
                root.browse(false);
                search.forceActiveFocus();
            }
        }
        MovieInput {
            id: search
            clearable: true

            visible: root.searchOpen
            Layout.preferredWidth: Math.min(320, root.width * 0.3)
            objectName: "mediaSearch"
            placeholderText: searchMode.visible && searchMode.currentIndex > 0 ? "Search " + searchMode.currentText.toLowerCase() + "…" : root.animeMode ? "Search anime…" : root.kind === "tv" ? "Search TV series…" : "Search movies…"
            onTextChanged: searchDelay.restart()
            onAccepted: root.applySearch()
        }

        Item {
            Layout.minimumWidth: 28
            Layout.maximumWidth: 28
            Layout.preferredHeight: 28

            ActivityIndicator {
                anchors.fill: parent
                active: root.active && !gallery.visible
                spinnerName: "movieLoadingIndicator"
                jobs: localService.jobs
                tasks: [task(root.loading, "browse", "Loading catalogue…"), task(root.detailLoading, "details", root.kind === "tv" ? "Loading series details…" : "Loading movie details…"), task(root.artworkLoading || logo.loading || backdrop.loading, "artwork", "Loading artwork…"), task(root.seasonsLoading || root.episodeLoading, "episodes", "Loading episodes…"), task(root.personalLoading, "personal", "Loading saved details…"), task(root.filesLoading, "files", "Checking local files…"), task(root.relatedLoading, "related", "Loading related titles…"), task(root.tab === "collections" && root.collectionsLoading, "collections", "Loading collections…"), task(root.extraLoading && ["watch", "spoilers", "person"].includes(root.tab), "extra", ({
                            "watch": "Loading viewing options…",
                            "spoilers": "Loading spoilers…",
                            "person": "Loading filmography…"
                        })[root.tab]), task(root.playLoading, "player", "Opening player…"), task(root.animeGenresLoading, "genres", "Loading anime genres…"), task(root.tab === "torrent" && root.tabLoading, "find", "Loading downloads…"), task(root.tab === "subtitles" && root.tabLoading, "subtitles", "Loading subtitles…"), task(localService.pendingDownloads > 0, "download", "Downloading media…"), task(localService.pendingChanges > 0, "library", "Updating local library…"), task(scanPanel.scanning || scanPanel.matching || scanPanel.importing, "scan", "Scanning local library…")]
            }
        }

        MovieIconButton {
            toolbar: true
            objectName: "searchButton"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            highlighted: root.searchOpen
            iconName: "search"
            text: "Search " + (root.kind === "tv" ? "TV series" : "movies")
            onClicked: {
                root.searchOpen = !root.searchOpen;
                if (root.searchOpen)
                    search.forceActiveFocus();
                else
                    search.text = "";
            }
        }

        MovieIconButton {
            toolbar: true
            objectName: "filtersButton"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            iconName: "sliders-horizontal"
            text: "Filters"
            enabled: !root.favorites || root.localMode
            highlighted: root.filtersOpen || ((!root.favorites || root.localMode) && MovieStyle.filtersActive(root.filters))
            onClicked: root.filtersOpen = !root.filtersOpen
        }

        MovieIconButton {
            toolbar: true
            objectName: "refreshButton"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            iconName: "refresh-cw"
            text: root.localMode ? "Refresh library" : "Refresh catalogue"
            enabled: root.localMode ? !scanPanel.scanning && !scanPanel.importing : !root.loading
            onClicked: {
                if (root.localMode) {
                    root.reviewPending = false;
                    root.error = "";
                    scanPanel.scan();
                } else {
                    searchDelay.stop();
                    root.browse(false, true, true);
                }
            }
        }

        MovieIconButton {
            toolbar: true
            objectName: "catalogueLayoutToggle"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            iconName: root.gridMode ? "panels-top-left" : "layout-grid"
            text: root.gridMode ? "Show poster rail" : "Show grid"
            onClicked: {
                root.gridMode = !root.gridMode;
                preferences.setValue("catalogue/grid", root.gridMode);
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "mediaNotificationsButton"
            iconName: "bell"
            text: "Notifications"
            highlighted: torrentPanel.jobs.some(job => job.active)
            onClicked: torrentPanel.showJobPanel()
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.topMargin: root.toolbarTarget ? 0 : root.toolbarHeight + 12
        spacing: 12

        RowLayout {
            visible: !!root.error
            Layout.fillWidth: true

            MovieText {
                text: root.error
                color: MovieStyle.danger
                Layout.fillWidth: true
                wrapMode: Text.Wrap
            }

            MovieButton {
                text: "Retry"
                onClicked: root.browse(false)
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            GridView {
                id: grid
                reuseItems: true

                cacheBuffer: height * 1.5
                objectName: "catalogueGrid"
                visible: root.gridMode
                width: parent.width * 0.51
                height: parent.height
                clip: true
                model: catalogue
                cellWidth: width / Math.max(2, Math.floor(width / 155))
                cellHeight: cellWidth * 1.5 + 48
                keyNavigationEnabled: true
                keyNavigationWraps: false
                onCurrentItemChanged: {
                    if (!root.updatingCatalogue && !root.keepLinkedSelection() && activeFocus && currentItem && !root.sameTitle(currentItem.title, root.selected))
                        root.selectTitle(currentItem.title);
                }
                Keys.onPressed: event => {
                    return root.releaseLinkedSelection(event);
                }
                Keys.onReturnPressed: event => {
                    if (currentItem)
                        root.activateCatalogue(currentItem.title, event.isAutoRepeat);
                }
                Keys.onEnterPressed: event => {
                    if (currentItem)
                        root.activateCatalogue(currentItem.title, event.isAutoRepeat);
                }
                onContentYChanged: pagination.restart()
                onHeightChanged: if (root.active && root.localMode)
                    pagination.restart()
                onWidthChanged: if (root.active && root.localMode)
                    pagination.restart()

                WheelScroll {
                    id: gridWheel
                    objectName: "gridWheel"
                    view: grid
                    smoothSteps: root.active
                    wheelStep: Math.max(360, grid.cellHeight * 1.25)
                }

                delegate: Poster {
                    deferArtwork: gridWheel.fastScrolling
                    required property string payload
                    readonly property var modelData: JSON.parse(payload)
                    required property int index

                    width: grid.cellWidth - 8
                    height: grid.cellHeight - 8
                    title: modelData
                    subtitle: modelData.profile?.role || ""
                    highlighted: root.sameTitle(root.selected, modelData)
                    onClicked: {
                        grid.forceActiveFocus();
                        grid.currentIndex = index;
                        root.selectTitle(modelData);
                    }
                }

                ScrollBar.vertical: MovieScrollBar {}
            }

            ColumnLayout {
                id: detail

                x: root.gridMode ? parent.width * 0.55 : 16
                width: root.gridMode ? parent.width * 0.45 : Math.min(parent.width * 0.7, 1000)
                height: root.gridMode ? parent.height : parent.height - Math.min(270, parent.height * 0.38)
                visible: !!root.selected.id
                spacing: 8

                Item {
                    visible: !root.selected.profile
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(72, Math.min(145, root.height * 0.17))

                    CrossfadeImage {
                        id: logo

                        resetOnSourceChange: true
                        anchors.fill: parent
                        source: root.selected.logo || ""
                        fillMode: Image.PreserveAspectFit
                        horizontalAlignment: Image.AlignLeft
                        imageWidth: 900
                    }

                    MovieText {
                        anchors.fill: parent
                        opacity: 1 - logo.imageOpacity
                        visible: opacity > 0
                        text: root.selected.title || ""
                        font.family: MovieStyle.fontFamily
                        font.pixelSize: fontSize(Math.min(48, root.width / 25))
                        font.bold: true
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        verticalAlignment: Text.AlignVCenter
                    }
                }

                MovieText {
                    visible: !root.selected.profile
                    Layout.fillWidth: true
                    text: [root.selected.year, root.animeMode ? root.selected.format : (root.selected.runtime ? root.selected.runtime + " min" : ""), root.animeMode && root.kind === "tv" && root.selected.episodesCount ? root.selected.episodesCount + (root.selected.episodesCount === 1 ? " episode" : " episodes") : "", (root.selected.genres || []).join(" / ")].filter(Boolean).join("   ·   ")
                    color: MovieStyle.muted
                }

                MovieText {
                    visible: root.animeMode && !!(root.selected.premiere || root.selected.sourceMaterial || root.selected.ageRating)
                    Layout.fillWidth: true
                    text: [root.selected.premiere, root.selected.sourceMaterial ? "Source: " + root.selected.sourceMaterial : "", root.selected.ageRating ? "Rated " + root.selected.ageRating : ""].filter(Boolean).join("   ·   ")
                    color: MovieStyle.muted
                    wrapMode: Text.Wrap
                }

                Ratings {
                    visible: !root.selected.profile
                    host: root.host
                    Layout.fillWidth: true
                    Layout.minimumHeight: 28
                    ratings: root.selected.ratings || []
                    title: root.selected
                }

                MovieText {
                    objectName: "movieReleaseNote"
                    visible: !!root.releaseNote
                    Layout.fillWidth: true
                    text: root.releaseNote
                    color: MovieStyle.muted
                    wrapMode: Text.Wrap
                }

                Flow {
                    visible: !root.selected.profile
                    Layout.fillWidth: true
                    spacing: 8

                    SplitButton {
                        id: watchButton
                        objectName: "onlineButton"
                        showLoading: false
                        busy: root.playLoading
                        enabled: !root.playLoading && (root.kind === "tv" || root.watchSources.length > 0)
                        text: root.canContinue ? "Continue S" + String(root.bookmark.season).padStart(2, "0") + "E" + String(root.bookmark.number).padStart(2, "0") : "Watch"
                        options: root.kind === "tv" ? (root.watchSources.length ? root.watchSources : ["Episodes"]).concat(Object.values(root.seriesLinks), ["Series links…"]) : root.watchSources
                        currentIndex: root.watchIndex
                        onTriggered: index => {
                            if (root.kind === "tv") {
                                const offset = index - Math.max(1, root.watchSources.length);
                                if (offset >= 0) {
                                    const url = Object.keys(root.seriesLinks)[offset];
                                    if (url)
                                        root.openWatchLink(url, null);
                                    else
                                        linkPanel.showFor(null);
                                    return;
                                }
                            }
                            root.watchIndex = index;
                            root.play(root.canContinue ? root.bookmark : null, !(root.localFiles.length && index === 0));
                        }
                    }

                    SplitButton {
                        visible: root.trailers.length > 0
                        text: root.trailers.length === 1 ? "Trailer" : "Trailers"
                        options: root.trailers.map(t => {
                            return t.title;
                        })
                        currentIndex: root.trailerIndex
                        onTriggered: index => {
                            root.trailerIndex = index;
                            if (root.trailers[index])
                                root.openUrl(root.trailers[index].url);
                        }
                    }

                    MovieIconButton {
                        visible: !!root.bookmark
                        iconName: "rotate-ccw"
                        text: "Clear episode bookmark"
                        onClicked: root.save({bookmark: null})
                    }

                    MovieIconButton {
                        objectName: "mediaFavorite"
                        favoriteControl: true
                        favorite: !!root.personal.favorite
                        onClicked: root.save({
                            "favorite": !root.personal.favorite
                        })
                    }

                    MovieIconButton {
                        iconName: "refresh-cw"
                        text: "Refresh title"
                        onClicked: root.refreshTitle()
                    }

                    HoldDelete {
                        localHint: "Delete local movie folder"
                        visible: root.kind === "movie" && root.localFiles.length > 0
                        torrent: root.localFiles.length > 0 && root.localFiles[0].torrent
                        onActivated: root.deleteLocal(root.localFiles[0].path)
                    }
                }

                Flow {
                    visible: !root.selected.profile
                    Layout.fillWidth: true
                    spacing: 4

                    MovieTab {
                        text: "Overview"
                        highlighted: root.tab === "overview"
                        onClicked: root.tab = "overview"
                    }

                    MovieTab {
                        objectName: "collectionsTab"
                        text: "Collections"
                        highlighted: root.tab === "collections"
                        onClicked: root.openCollections(false)
                    }

                    MovieTab {
                        text: "Cast"
                        visible: !root.animeMode || root.cast.length > 0
                        highlighted: root.tab === "cast"
                        onClicked: root.tab = "cast"
                    }

                    MovieTab {
                        objectName: "episodesTab"
                        text: "Episodes"
                        visible: root.kind === "tv"
                        highlighted: root.tab === "episodes"
                        onClicked: {
                            root.tab = "episodes";
                            if (!root.episodes.length)
                                root.loadEpisodes(false);
                        }
                    }

                    MovieTab {
                        text: "Services"
                        visible: !root.animeMode
                        highlighted: root.tab === "watch"
                        onClicked: root.extra("watch")
                    }

                    MovieTab {
                        objectName: "spoilersTab"
                        text: "Spoilers"
                        visible: root.kind === "movie" || root.animeMode
                        highlighted: root.tab === "spoilers"
                        onClicked: root.extra("spoilers")
                    }

                    MovieTab {
                        text: "Subtitles"
                        visible: root.localFiles.length > 0
                        highlighted: root.tab === "subtitles"
                        onClicked: {
                            root.subtitlePath = root.kind === "movie" ? root.localFiles[0].path : root.subtitlePath;
                            root.tab = "subtitles";
                        }
                    }

                    MovieTab {
                        objectName: "findTab"
                        text: "Find"
                        visible: root.localFiles.length === 0
                        highlighted: root.tab === "torrent"
                        onClicked: {
                            root.torrentEpisode = ({});
                            root.tab = "torrent";
                        }
                    }
                }

                MovieText {
                    visible: !!root.detailError
                    Layout.fillWidth: true
                    text: root.detailError
                    color: MovieStyle.danger
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                }

                ScrollArea {
                    visible: !["collections", "cast", "person", "episodes", "torrent", "subtitles"].includes(root.tab)
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    contentWidth: availableWidth

                    ColumnLayout {
                        width: parent.width
                        spacing: 12

                        MovieText {
                            visible: root.tab === "overview"
                            Layout.fillWidth: true
                            text: root.selected.plot || (root.titleLoading ? "" : "No synopsis available.")
                            wrapMode: Text.Wrap
                            font.family: MovieStyle.fontFamily
                            font.pixelSize: fontSize(16)
                        }

                        MovieText {
                            visible: root.tab === "overview"
                            Layout.fillWidth: true
                            text: root.animeMode ? (root.selected.studios || []).join(" / ") : (root.selected.countries || []).map(Countries.label).join(" / ")
                            color: MovieStyle.muted
                            wrapMode: Text.Wrap
                        }

                        MovieText {
                            visible: root.tab === "overview" && root.animeMode && !!root.selected.background
                            Layout.fillWidth: true
                            text: root.selected.background || ""
                            wrapMode: Text.Wrap
                            color: MovieStyle.muted
                        }

                        Repeater {
                            model: root.tab === "overview" ? [
                                {
                                    "label": "Directed by",
                                    "people": root.directors
                                },
                                {
                                    "label": "Written by",
                                    "people": root.writers
                                },
                                {
                                    "label": root.animeMode ? "Voices" : "Starring",
                                    "people": root.stars
                                }
                            ] : []

                            ColumnLayout {
                                required property var modelData

                                Layout.fillWidth: true
                                visible: modelData.people.length > 0
                                spacing: 3

                                MovieText {
                                    text: modelData.label
                                    color: MovieStyle.muted
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 4

                                    Repeater {
                                        model: modelData.people

                                        RowLayout {
                                            required property var modelData

                                            spacing: 0

                                            CrossfadeImage {
                                                source: modelData.image || ""
                                                imageWidth: 84
                                                Layout.preferredWidth: 36
                                                Layout.preferredHeight: 48
                                            }

                                            MovieButton {
                                                text: modelData.name
                                                enabled: !!modelData.id || !!modelData.url
                                                onClicked: root.showPerson(modelData)
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        ImageStrip {
                            visible: root.tab === "overview" && images.length > 0
                            Layout.fillWidth: true
                            Layout.preferredHeight: visible ? 116 : 0
                            images: root.selected.screenshots || []
                            onActivated: index => {
                                return gallery.show(images, index, root.selected.title);
                            }
                        }

                        Repeater {
                            model: root.tab === "watch" ? root.links : []

                            MovieButton {
                                required property var modelData

                                text: modelData.name
                                onClicked: root.openUrl(modelData.url)
                            }
                        }

                        MovieText {
                            visible: root.tab === "watch" && !root.extraLoading && !root.links.length
                            text: "No viewing options found."
                            color: MovieStyle.muted
                        }

                        MovieText {
                            visible: root.tab === "spoilers"
                            Layout.fillWidth: true
                            text: root.spoiler
                            wrapMode: Text.Wrap
                        }
                    }
                }

                Collections {
                    objectName: "collectionsView"
                    visible: root.tab === "collections"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    sections: root.collectionSections
                    loading: root.collectionsLoading
                    loaded: root.collectionsLoaded
                    error: root.collectionsError
                    onActivated: title => {
                        return root.animeMode ? root.openRelated(title) : root.selectTitle(title);
                    }
                }

                TorrentSearch {
                    id: torrentPanel

                    showStatus: false
                    showLoading: false
                    jobPanelParent: root
                    service: localService
                    host: root.host
                    objectName: "torrentSearch"
                    visible: root.tab === "torrent"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    title: Object.assign({}, root.selected, root.torrentEpisode)
                    onImported: root.refreshLocalLibrary()
                    onReviewRequested: root.tab = "torrent"
                }

                Subtitles {
                    id: subtitlePanel

                    showStatus: false
                    spaceId: root.spaceId
                    showLoading: false
                    host: root.host
                    objectName: "subtitleBrowser"
                    visible: root.tab === "subtitles" && root.localFiles.length > 0
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    files: root.localFiles
                    requestedPath: root.subtitlePath
                }

                ListView {
                    id: castView

                    visible: root.tab === "cast"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    model: visible ? root.cast : []
                    spacing: 8

                    WheelScroll {
                        view: castView
                    }

                    ScrollBar.vertical: MovieScrollBar {}

                    delegate: MovieButton {
                        id: castRow

                        required property var modelData

                        width: castView.width
                        implicitHeight: Math.max(68, castText.implicitHeight + 16)
                        text: modelData.name
                        enabled: !!modelData.id || !!modelData.url
                        onClicked: root.showPerson(modelData)

                        contentItem: RowLayout {
                            spacing: 12

                            CrossfadeImage {
                                source: castRow.modelData.image || ""
                                imageWidth: 84
                                Layout.preferredWidth: 42
                                Layout.preferredHeight: 60
                            }

                            ColumnLayout {
                                id: castText

                                Layout.fillWidth: true

                                MovieText {
                                    text: castRow.modelData.name
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                }

                                MovieText {
                                    text: castRow.modelData.role || ""
                                    color: MovieStyle.muted
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                }
                            }
                        }
                    }
                }

                GridView {
                    id: filmography
                    reuseItems: true
                    function activate(t) {
                        if (t.malId)
                            root.openRelated(t);
                        else
                            root.selectTitle(t);
                    }
                    footer: MovieButton {
                        visible: !!root.personDetails.nextPage
                        text: "More credits"
                        enabled: !root.extraLoading
                        onClicked: root.showPerson(root.personDetails, root.personDetails.nextPage)
                    }

                    cacheBuffer: height
                    objectName: "filmography"
                    activeFocusOnTab: true
                    keyNavigationEnabled: true
                    Keys.onReturnPressed: {
                        if (currentItem)
                            filmography.activate(currentItem.title);
                    }
                    Keys.onEnterPressed: {
                        if (currentItem)
                            filmography.activate(currentItem.title);
                    }
                    visible: root.tab === "person"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    cellWidth: width / Math.max(1, Math.floor(width / 140))
                    cellHeight: cellWidth * 1.5 + 48
                    model: visible ? root.personCredits.filter(t => {
                        return root.personRole === "All" || (t.roles || []).includes(root.personRole);
                    }).sort((a, b) => {
                        return Number(b.year || 0) - Number(a.year || 0);
                    }) : []

                    WheelScroll {
                        id: filmographyWheel
                        view: filmography
                        smoothSteps: root.active
                        wheelStep: Math.max(360, filmography.cellHeight * 1.25)
                    }

                    ScrollBar.vertical: MovieScrollBar {}

                    header: Column {
                        CrossfadeImage {
                            visible: !!source.toString()
                            source: root.personDetails.image || ""
                            width: 110
                            height: 150
                            imageWidth: 220
                        }
                        MovieButton {
                            visible: !!root.personDetails.url
                            text: "AniList"
                            onClicked: root.openUrl(root.personDetails.url)
                        }
                        width: filmography.width
                        spacing: 12
                        bottomPadding: 16

                        MovieText {
                            width: parent.width
                            text: root.personDetails.name || ""
                            font.family: MovieStyle.fontFamily
                            font.pixelSize: fontSize(22)
                            font.bold: true
                            wrapMode: Text.Wrap
                        }

                        MovieText {
                            width: parent.width
                            textFormat: Text.PlainText
                            text: root.personDetails.biography || ""
                            wrapMode: Text.Wrap
                        }

                        Flow {
                            width: parent.width
                            spacing: 4

                            Repeater {
                                model: root.personRoles

                                MovieButton {
                                    required property string modelData

                                    text: modelData
                                    highlighted: root.personRole === modelData
                                    onClicked: {
                                        root.personRole = modelData;
                                        filmography.positionViewAtBeginning();
                                    }
                                }
                            }
                        }
                    }

                    delegate: Poster {
                        deferArtwork: filmographyWheel.fastScrolling
                        required property var modelData

                        width: filmography.cellWidth - 8
                        height: filmography.cellHeight - 8
                        title: modelData
                        subtitle: (modelData.characters || []).join(", ")
                        onClicked: filmography.activate(modelData)
                    }
                }

                ColumnLayout {
                    visible: root.tab === "episodes"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 12

                    RowLayout {
                        visible: !root.animeMode
                        Layout.fillWidth: true
                        Layout.fillHeight: false
                        Layout.preferredHeight: visible ? 42 : 0

                        MovieChoice {
                            id: seasonPicker

                            // A changed model resets the index; follow root.season again.
                            function sync() {
                                currentIndex = root.seasons.indexOf(root.season);
                            }

                            objectName: "seasonPicker"
                            enabled: root.seasons.length > 0
                            Layout.preferredWidth: 160
                            model: root.seasons.map(s => {
                                return s === "0" ? "Specials" : "Season " + s;
                            })
                            onModelChanged: sync()
                            onActivated: index => {
                                root.season = root.seasons[index];
                            }
                            Accessible.name: "Season"
                        }

                        MovieIconButton {
                            objectName: "findSeason"
                            iconName: "file-search-corner"
                            text: "Find selected season"
                            visible: !root.localMode || !root.localFiles.some(file => Number(file.season) === Number(root.season))
                            enabled: root.seasons.length > 0
                            onClicked: {
                                root.torrentEpisode = ({
                                        "season": root.season
                                    });
                                root.tab = "torrent";
                            }
                        }
                    }

                    ListView {
                        id: episodeView

                        objectName: "episodeList"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: root.tab === "episodes" ? episodeCatalogue : null
                        spacing: 8

                        WheelScroll {
                            view: episodeView
                        }

                        ScrollBar.vertical: MovieScrollBar {}

                        delegate: EpisodeRow {
                            required property string payload

                            width: episodeView.width
                            episode: JSON.parse(payload)
                            bookmarked: !!root.bookmark && Number(episode.season) === root.bookmark.season && Number(episode.number) === root.bookmark.number
                            findAvailable: !root.localMode || !localFile.path
                            localFile: root.localFiles.find(file => {
                                return Number(file.season) === Number(episode.season) && Number(file.episode) === Number(episode.number);
                            }) || ({})
                            // An explicit online choice streams even episodes kept locally.
                            onClicked: root.play(episode, root.localFiles.length > 0 && root.watchIndex > 0)
                            onOptionsRequested: linkPanel.showFor(episode)
                            onFindRequested: {
                                root.torrentEpisode = ({
                                        "season": episode.season,
                                        "episode": episode.number,
                                        "episodeTitle": episode.title
                                    });
                                root.tab = "torrent";
                            }
                            onSubtitlesRequested: {
                                root.subtitlePath = localFile.path;
                                root.tab = "subtitles";
                            }
                            onDeleteRequested: path => {
                                return root.deleteLocal(path);
                            }
                        }

                        footer: Column {
                            width: episodeView.width

                            MovieText {
                                visible: !root.episodeLoading && !root.episodes.length
                                text: "No episodes available yet."
                                color: MovieStyle.muted
                            }

                            MovieButton {
                                visible: !!root.episodeNext
                                text: "More episodes"
                                enabled: !root.episodeLoading
                                onClicked: root.loadEpisodes(true)
                            }
                        }
                    }
                }
            }

            ListView {
                id: rail
                reuseItems: true

                cacheBuffer: width * 2
                objectName: "catalogueRail"
                visible: !root.gridMode
                anchors.bottom: parent.bottom
                width: parent.width
                height: Math.min(250, parent.height * 0.36)
                orientation: ListView.Horizontal
                spacing: 12
                clip: true
                model: catalogue
                keyNavigationEnabled: true
                keyNavigationWraps: false
                onCurrentItemChanged: {
                    if (!root.updatingCatalogue && !root.keepLinkedSelection() && activeFocus && currentItem && !root.sameTitle(currentItem.title, root.selected))
                        root.selectTitle(currentItem.title);
                }
                Keys.onPressed: event => {
                    return root.releaseLinkedSelection(event);
                }
                Keys.onReturnPressed: event => {
                    if (currentItem)
                        root.activateCatalogue(currentItem.title, event.isAutoRepeat);
                }
                Keys.onEnterPressed: event => {
                    if (currentItem)
                        root.activateCatalogue(currentItem.title, event.isAutoRepeat);
                }
                onContentXChanged: pagination.restart()
                onWidthChanged: if (root.active && root.localMode)
                    pagination.restart()

                WheelScroll {
                    id: railWheel
                    view: rail
                    smoothSteps: root.active
                    orientation: Qt.Horizontal
                    verticalToHorizontal: true
                    wheelStep: 360
                }

                delegate: Poster {
                    deferArtwork: railWheel.fastScrolling
                    required property string payload
                    readonly property var modelData: JSON.parse(payload)
                    required property int index

                    width: (rail.height - 42) / 1.5
                    height: rail.height
                    title: modelData
                    subtitle: modelData.profile?.role || ""
                    highlighted: root.sameTitle(root.selected, modelData)
                    onClicked: {
                        rail.forceActiveFocus();
                        rail.currentIndex = index;
                        root.selectTitle(modelData);
                    }
                }

                ScrollBar.horizontal: MovieScrollBar {}
            }

            MovieText {
                objectName: "mediaEmptyState"
                anchors.centerIn: parent
                visible: !root.loading && !root.titles.length
                text: root.error ? "" : root.localMode ? (search.text.trim() || Object.values(root.filters).some(Boolean) ? "No matching library titles." : "No local titles yet.") : root.favorites ? "No saved favorites yet." : root.searchBy ? "No matching profiles." : "No matching titles."
                color: MovieStyle.muted
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 42
        }
    }
}
