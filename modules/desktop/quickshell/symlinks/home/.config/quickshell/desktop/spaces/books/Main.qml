import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtCore
import Quickshell
import "../../ui"
import "../movies"
import "../movies/Catalogue.js" as Catalogue

Item {
    id: root
    objectName: "booksBrowser"
    property var host
    property var books: []
    property var selected: ({})
    property bool active: false
    property var toolbarTarget: null
    property var backdropTarget: null
    property real toolbarHeight: 46
    property var initialFocus: searchOpen ? search : gridMode ? grid : rail
    readonly property Item catalogueFocus: gridMode ? grid : rail
    readonly property list<Item> navigationTabs: [libraryTab, browseTab, favoritesTab]
    property bool initialized: false
    property bool needsBrowse: false
    property bool needsLocalRefresh: false
    property bool needsDetails: false
    function fontSize(value) {
        return Math.round(value * MovieStyle.fontSize / 14);
    }
    property var personal: ({
            favorite: false
        })
    property var filters: ({})
    property string nextPage: ""
    property string error: ""
    // Provider setup errors outlive catalogue errors until Retry rereads it.
    property string setupError: ""
    property var deliverNotification: (title, body) => Quickshell.execDetached(["notify-send", "--app-name=Books", "--", title, String(body).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")])
    property string detailError: ""
    property bool loading: true
    property bool detailLoading: false
    property bool favorites: false
    property bool localMode: false
    property var localBooks: null
    onLocalModeChanged: if (!localMode)
        localBooks = null
    property var localFiles: []
    property bool searchOpen: false
    readonly property bool browsing: !localMode && !favorites
    readonly property bool manga: sourceChoice.currentIndex === 2
    readonly property bool audioShelf: sourceChoice.currentIndex === 1
    readonly property bool audioBook: ["audiobooks", "appleaudio"].includes(selected.source)
    readonly property string shelf: audioShelf ? "audiobooks" : sourceChoice.currentIndex === 3 ? "comics" : sourceChoice.currentIndex === 4 ? "periodicals" : ""
    readonly property bool serialized: ["anilist", "comics", "periodicals"].includes(selected.source) && !selected.profile
    readonly property bool archive: (audioShelf || sourceChoice.currentIndex === 0) && !!filters.scans
    readonly property var searchFields: manga ? ["Title", "Characters", "Staff"] : audioShelf && !archive ? ["All"] : shelf ? ["All", "Title", "Author", "Subject"] : ["All", "Title", "Author", "Subject", "ISBN"]
    property int fieldIndex: 0
    readonly property string fieldLabel: searchFields[fieldIndex] || searchFields[0]
    readonly property string searchBy: browsing && searchOpen && search.text.trim() && fieldIndex ? fieldLabel.toLowerCase() : ""
    readonly property bool peopleSearch: ["characters", "staff"].includes(searchBy) || (searchBy === "author" && !archive && !shelf)
    readonly property var catalogueFilters: shelf ? Object.assign({}, filters, {shelf: shelf}) : filters
    property var savedFilters: ({})
    property bool filtersOpen: false
    onSearchOpenChanged: if (!searchOpen)
        fieldIndex = 0
    function changeSource(index) {
        sourceChoice.currentIndex = index;
        fieldIndex = 0;
        filters = savedFilters[index] || {};
        syncFilterControls();
        searchDelay.stop();
        clearSelection();
        browse(false, false);
    }
    function applyFilters(values) {
        filters = values;
        savedFilters[sourceChoice.currentIndex] = values;
        syncFilterControls();
        searchDelay.stop();
        clearSelection();
        browse(false, false);
    }
    function syncFilterControls() {
        archiveOnly.checked = !!filters.scans;
        subjectFilter.text = filters.subject || "";
        languageFilter.text = filters.language || "";
        minYear.text = filters.minYear || "";
        maxYear.text = filters.maxYear || "";
        genreFilter.currentIndex = Math.max(0, genreFilter.model.indexOf(filters.genre));
        sortFilter.currentIndex = Math.max(0, sortFilter.keys.indexOf(filters.sort));
    }
    readonly property bool scanOpen: scanDialog.opened
    property alias localScan: scanPanel
    property alias scanPopup: scanDialog
    // A review that arrives while hidden or outside My Library waits for it.
    property bool reviewPending: false
    property bool gridMode: false
    property int browseGeneration: 0
    property int selectionGeneration: 0
    // Refresh supersedes only metadata hydration, not favorite or file requests.
    property int detailGeneration: 0
    property int authorGeneration: 0
    property int editionsGeneration: 0
    property string tab: "overview"
    property var author: ({})
    property var authorDetails: ({})
    property var authorWorks: []
    property var authorFilters: ({})
    property string authorNext: ""
    property string authorError: ""
    property bool authorLoading: false
    property var editions: []
    property string editionsNext: ""
    property string editionsError: ""
    property bool editionsLoading: false
    property var links: []
    readonly property var searchLinks: links.filter(p => !p.needsIsbn)
    readonly property var bookLinks: selected.linkIsbn ? links : searchLinks
    function openLink(provider, book) {
        const generation = selectionGeneration;
        service.request("link", {
            providerId: provider.id,
            title: book.title,
            isbn: book.linkIsbn || ""
        }, (result, failure) => {
            if (!root.active || generation !== root.selectionGeneration)
                return;
            if (failure)
                root.error = failure;
            else
                Browser.open(result.url, "books", "", root.host);
        });
    }
    property var providerNames: []
    property bool canDownloadOffers: false
    property var onlineOffers: []
    property bool offersChecked: false
    property bool offersLoading: false
    property bool providerResolving: false
    property int offersGeneration: 0
    property int offerIndex: 0
    property string offersError: ""
    property var findOffers: []
    property bool findOffersLoading: false
    property string findOffersError: ""
    property string findOffersInfo: ""
    property int findGeneration: 0
    property bool updatingCatalogue: false
    readonly property bool workSelected: !!selected.id && selected.source !== "provider" && /^OL\d+W$/.test(String(selected.id))
    readonly property bool findLoading: tab === "torrent" && (torrentFind.connectionLoading || torrentFind.searching || torrentFind.extraSearching || torrentFind.reviewLoading || torrentFind.moreLoading)
    readonly property bool busy: releases.busy || loading || detailLoading || offersLoading || providerResolving || findOffersLoading || (tab === "author" && authorLoading) || (tab === "editions" && editionsLoading) || findLoading || localService.pendingDownloads > 0 || localService.pendingChanges > 0 || service.activeJobCount > 0 || scanPanel.scanning || scanPanel.matching || scanPanel.importing
    readonly property string readingAction: selected.ebookAccess === "public" ? "Read on Open Library" : selected.ebookAccess === "borrowable" ? "Borrow on Open Library" : selected.ebookAccess === "printdisabled" ? "Preview on Open Library" : ""

    ListModel {
        id: catalogue
    }
    ListModel {
        id: authorCatalogue
    }
    Settings {
        id: preferences
        location: "file://" + (Quickshell.env("XDG_CONFIG_HOME") || Quickshell.env("HOME") + "/.config") + "/quickshell/desktop/spaces/books/books-ui.ini"
    }
    BooksService {
        id: service
        onFailed: message => {
            root.error = message;
            root.loading = false;
        }
        onJobStartFailed: message => {
            activity.reportError("Book transfer", message);
            root.deliverNotification("Book transfer", message);
        }
        onJobFinished: job => {
            if (job.state === "finished") {
                root.refreshLocalLibrary();
                root.deliverNotification(job.title || "Book transfer", "Book downloaded to " + job.result.path);
            } else if (job.state !== "cancelled" && job.error) {
                if (service.stopped)
                    activity.reportError(job.title || "Book transfer", job.error);
                root.deliverNotification(job.title || "Book transfer", job.error);
            }
        }
    }
    TorrentService {
        id: localService
        spaceId: "books"
        monitorJobs: true
        libraryService: service
        foreground: root.active
        monitorKind: "book"
        onLibraryChanged: root.refreshLocalLibrary()
    }
    OperationCenter {
        id: activity
        objectName: "booksNotifications"
        parent: root
        heading: "Notifications"
        iconName: "bell"
        showEmpty: true
        jobs: service.jobs.concat(torrentFind.notificationJobs)
        onCancelRequested: jobId => service.cancelJob(jobId)
        onActionRequested: job => {
            if (job.torrentJob) {
                root.tab = "torrent";
                torrentFind.review(job.torrentJob);
                close();
            } else
                service.retryJob(job.job_id);
        }
        onDeleteRequested: job => torrentFind.deleteJob(job.torrentJob)
    }
    function refreshLocalLibrary() {
        if (!active) {
            needsLocalRefresh = true;
            return;
        }
        needsLocalRefresh = false;
        const generation = selectionGeneration;
        if (selected.id)
            service.request("local_files", {
                title: Object.assign({}, selected, {
                    kind: "book"
                })
            }, (result, failure) => {
                if (generation === selectionGeneration && !failure)
                    localFiles = result;
            });
        if (localMode)
            browse(false, false);
    }

    ArtworkCache {
        id: bookArt
        spaceId: "books"
    }
    // My Library → Refresh scans Documents/Books at once; only files it cannot
    // identify open this modeless review above the catalogue (Movies' contract).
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
                    text: "Unidentified books"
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
                objectName: "booksScan"
                Layout.fillWidth: true
                Layout.fillHeight: true
                showStatus: false
                showLoading: false
                showScanControls: false
                service: localService
                kind: "book"
                onImported: fromScan => {
                    if (!fromScan)
                        root.refreshLocalLibrary();
                    if (!scanPanel.review.length)
                        scanDialog.close();
                }
                onScanFinished: {
                    root.refreshLocalLibrary();
                    if (scanPanel.error) {
                        root.error = scanPanel.error;
                    } else if (scanPanel.review.length) {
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
    Rectangle {
        objectName: "booksBackground"
        parent: root.backdropTarget || root
        anchors.fill: parent
        z: root.backdropTarget ? 0 : -1
        visible: root.active
        color: "#000000"
    }

    function activate() {
        if (active)
            (gridMode ? grid : rail).forceActiveFocus();
    }
    function sameBook(a, b) {
        return !!(a && b && a.id && b.id && a.id === b.id);
    }
    function updateCatalogue(items, append) {
        updatingCatalogue = true;
        books = Catalogue.update(catalogue, books, items, append);
        updatingCatalogue = false;
    }
    function updateAuthorWorks(items, append) {
        authorWorks = Catalogue.update(authorCatalogue, authorWorks, items, append);
    }
    function updateBook(book) {
        if (!book || !book.id)
            return;
        const index = books.findIndex(item => item.id === book.id);
        if (index >= 0) {
            const next = books.slice();
            next[index] = book;
            books = next;
            catalogue.setProperty(index, "payload", JSON.stringify(book));
            if (localBooks)
                localBooks = localBooks.map(item => item.id === book.id ? book : item);
        }
        if (sameBook(selected, book))
            selected = book;
    }
    function clearSelection() {
        ++authorGeneration;
        authorLoading = false;
        tab = "overview";
        ++selectionGeneration;
        ++detailGeneration;
        listenButton.currentIndex = 0;
        resetOffers();
        resetFindOffers();
        detailDelay.stop();
        needsDetails = false;
        selected = ({});
        personal = ({
                favorite: false
            });
        detailLoading = false;
        detailError = "";
    }
    function chooseFirstIfNeeded() {
        if (books.length && !books.some(book => sameBook(book, selected)))
            selectBook(books[0]);
        else if (!books.length)
            clearSelection();
        else if (selected.profile && (tab !== "author" || (selected.profile.source !== "anilist" && authorFilters !== catalogueFilters)))
            showAuthor(selected.profile);
    }
    function showLocalBooks(items) {
        searchDelay.stop();
        localBooks = active ? items : null;
        const query = search.text.trim().toLowerCase();
        updateCatalogue(items.filter(book => !query || [book.title, ...(book.authors || []).map(author => author.name)].join(" ").toLowerCase().includes(query)), false);
        chooseFirstIfNeeded();
    }
    function applySearch() {
        searchDelay.stop();
        if (localMode && localBooks)
            showLocalBooks(localBooks);
        else if (!localMode || !loading)
            browse(false, false);
    }
    function browse(append, force) {
        if (!append)
            searchDelay.stop();
        if (!active) {
            needsBrowse = true;
            return;
        }
        needsBrowse = false;
        if (localMode) {
            localBooks = null;
            const generation = ++browseGeneration;
            loading = true;
            error = "";
            nextPage = "";
            service.request("local_list", {
                kind: "book"
            }, (result, failure) => {
                if (generation !== browseGeneration)
                    return;
                loading = false;
                if (failure) {
                    error = failure;
                    return;
                }
                showLocalBooks(result);
            });
            return;
        }
        if (append && (loading || !nextPage))
            return;
        const offset = append ? Number(nextPage) : 0;
        const generation = ++browseGeneration;
        const args = {
            query: search.text,
            filters: favorites ? {} : Object.assign({}, peopleSearch ? {} : catalogueFilters, searchBy || manga ? {
                searchBy: searchBy || "manga"
            } : {}),
            favorites: favorites,
            offset: offset,
            refresh: !!force
        };
        loading = true;
        error = "";
        if (!append && !favorites)
            service.request("snapshot", args, (result, failure) => {
                // A late snapshot must not replace the live page it was meant to precede.
                if (generation !== browseGeneration || !loading || failure || !result)
                    return;
                updateCatalogue(result.items || [], false);
                nextPage = result.next || "";
                chooseFirstIfNeeded();
                if (result.warning)
                    error = result.warning;
            });
        service.request("browse", args, (result, failure) => {
            if (generation !== browseGeneration)
                return;
            loading = false;
            if (failure) {
                error = failure;
                return;
            }
            if (!result) {
                error = "No book results were returned.";
                return;
            }
            updateCatalogue(result.items || [], append);
            nextPage = result.next && result.next !== String(offset) ? result.next : "";
            pagination.restart();
            if (result.warning)
                error = result.warning;
            if (!append)
                chooseFirstIfNeeded();
        });
    }
    function selectBook(book) {
        if (!book || !book.id)
            return;
        if (book.profile) {
            if (!sameBook(book, selected) || tab !== "author") {
                clearSelection();
                selected = book;
                showAuthor(book.profile);
            }
            return;
        }
        if (sameBook(book, selected)) {
            if (tab === "author")
                tab = "overview";
            return;
        }
        const generation = ++selectionGeneration;
        listenButton.currentIndex = 0;
        ++detailGeneration;
        resetOffers();
        resetFindOffers();
        ++authorGeneration;
        ++editionsGeneration;
        detailDelay.stop();
        needsDetails = false;
        selected = book;
        personal = ({
                favorite: !!book.favorite
            });
        localFiles = [];
        detailLoading = workSelected;
        detailError = "";
        tab = "overview";
        author = ({});
        authorDetails = ({});
        authorWorks = [];
        authorCatalogue.clear();
        authorNext = "";
        authorError = "";
        authorLoading = false;
        editions = [];
        editionsNext = "";
        editionsError = "";
        editionsLoading = false;
        if (workSelected)
            service.request("personal", {
                book: book
            }, (result, failure) => {
                if (generation === selectionGeneration && !failure && result)
                    personal = result;
            });
        service.request("local_files", {
            title: Object.assign({}, book, {
                kind: "book"
            })
        }, (result, failure) => {
            if (generation === selectionGeneration && !failure)
                localFiles = result;
        });
        if (workSelected) {
            if (active)
                detailDelay.restart();
            else
                needsDetails = true;
        }
    }
    Timer {
        id: detailDelay
        interval: 170
        onTriggered: root.loadDetails(false)
    }
    function loadDetails(refresh) {
        if (!workSelected)
            return;
        const generation = ++detailGeneration;
        needsDetails = false;
        detailLoading = true;
        detailError = "";
        service.request("details", {
            book: selected,
            refresh: !!refresh
        }, (result, failure) => {
            if (generation !== detailGeneration)
                return;
            detailLoading = false;
            if (failure) {
                detailError = failure;
                return;
            }
            if (!result)
                return;
            const details = Object.assign({}, result);
            // A stale-copy notice belongs to this reply, not to the book record.
            delete details.warning;
            selected = Object.assign({}, selected, details);
            updateBook(selected);
            detailError = result.warning || "";
        });
    }
    function refreshBook() {
        if (!workSelected)
            return;
        resetOffers();
        detailDelay.stop();
        loadDetails(true);
    }
    function saveFavorite(value) {
        if (!workSelected && !serialized && !audioBook)
            return;
        const generation = selectionGeneration;
        const updated = Object.assign({}, selected, {
            favorite: !!value
        });
        selected = updated;
        personal = ({
                favorite: !!value
            });
        updateBook(updated);
        service.request("save", {
            book: updated,
            favorite: !!value
        }, (result, failure) => {
            if (generation !== selectionGeneration)
                return;
            if (failure) {
                personal = ({
                        favorite: !value
                    });
                selected = Object.assign({}, selected, {
                    favorite: !value
                });
                updateBook(selected);
                detailError = failure;
            } else if (result)
                personal = result;
            if (root.favorites && !value)
                root.browse(false);
        });
    }
    function showAuthor(person) {
        if (!person || !person.id)
            return;
        const generation = ++authorGeneration;
        author = Object.assign({}, person);
        authorFilters = selected.profile && person.source !== "anilist" ? catalogueFilters : ({});
        authorDetails = ({
                name: person.name || "Unknown author"
            });
        authorWorks = [];
        authorCatalogue.clear();
        authorNext = "";
        authorError = "";
        authorLoading = true;
        tab = "author";
        if (author.source === "anilist") {
            loadAuthorWorks(false, generation);
            return;
        }
        service.request("authorDetails", {
            author: author
        }, (result, failure) => {
            if (generation !== authorGeneration)
                return;
            if (failure)
                authorError = failure;
            else if (result) {
                authorDetails = result;
                if (result.warning)
                    authorError = result.warning;
            }
        });
        loadAuthorWorks(false, generation);
    }
    function loadAuthorWorks(append, ownerGeneration) {
        if (authorLoading && append)
            return;
        const requested = append ? authorNext : "0";
        const generation = ownerGeneration === undefined ? authorGeneration : ownerGeneration;
        const offset = append ? Number(requested) : 0;
        authorLoading = true;
        service.request("authorWorks", {
            author: author,
            filters: authorFilters,
            offset: offset
        }, (result, failure) => {
            if (generation !== authorGeneration)
                return;
            authorLoading = false;
            if (failure) {
                authorError = failure;
                return;
            }
            if (result.profile)
                authorDetails = result.profile;
            updateAuthorWorks(result.items || [], append);
            authorNext = result.next || "";
            if (result.warning)
                authorError = result.warning;
        });
    }
    function loadEditions(append) {
        if (!workSelected || (append && (editionsLoading || !editionsNext)))
            return;
        const generation = ++editionsGeneration;
        const offset = append ? Number(editionsNext) : 0;
        editionsLoading = true;
        editionsError = "";
        service.request("editions", {
            book: selected,
            offset: offset
        }, (result, failure) => {
            if (generation !== editionsGeneration)
                return;
            editionsLoading = false;
            if (failure) {
                editionsError = failure;
                return;
            }
            const byId = new Map((append ? editions : []).map(edition => [edition.id, edition]));
            for (const edition of result.items || [])
                byId.set(edition.id, edition);
            editions = Array.from(byId.values());
            editionsNext = result.next || "";
            if (result.warning)
                editionsError = result.warning;
        });
    }
    function maybeLoadMore() {
        if (!active || searchDelay.running || loading || error || !nextPage || favorites || (tab === "author" && !selected.profile))
            return;
        const nearEnd = gridMode ? grid.contentY + grid.height >= grid.contentHeight - grid.cellHeight * 2 : (rail.contentX > rail.originX || rail.currentIndex >= books.length - 5) && rail.contentX + rail.width >= rail.contentWidth - rail.width * 0.5;
        if (nearEnd)
            browse(true, false);
    }
    function filterBySubject(subject) {
        // Subjects filter the Open Library catalogue, not saved or local lists.
        localMode = false;
        favorites = false;
        tab = "overview";
        scanDialog.close();
        if (manga || shelf)
            sourceChoice.currentIndex = 0;
        fieldIndex = 0;
        applyFilters(Object.assign({}, savedFilters[sourceChoice.currentIndex] || {}, {
            subject: subject
        }));
    }
    function languageLabel(code) {
        const known = {
            eng: "English",
            spa: "Spanish",
            fre: "French",
            fra: "French",
            ger: "German",
            deu: "German",
            ita: "Italian",
            por: "Portuguese",
            jpn: "Japanese",
            chi: "Chinese",
            zho: "Chinese",
            rus: "Russian",
            ara: "Arabic",
            hin: "Hindi",
            kor: "Korean",
            vie: "Vietnamese",
            dut: "Dutch",
            nld: "Dutch",
            swe: "Swedish",
            nor: "Norwegian",
            dan: "Danish",
            fin: "Finnish",
            pol: "Polish",
            heb: "Hebrew",
            tur: "Turkish",
            ind: "Indonesian",
            cat: "Catalan",
            lat: "Latin",
            grc: "Ancient Greek",
            gre: "Greek"
        };
        return known[code] || String(code).toUpperCase();
    }
    function showReleases() {
        releases.requested = true;
        tab = "releases";
    }
    function listen(chapter) {
        host.openModule("music", {
            item: {source: "audiobooks", kind: "album", id: selected.id, title: selected.title, cover: selected.coverSmall},
            play: true,
            chapter: chapter || ""
        });
    }
    readonly property var readingChoices: {
        const choices = [];
        if (workSelected && providerNames.length) {
            if (!offersChecked)
                choices.push({label: "Find online offers", action: "offers"});
            else
                onlineOffers.forEach((offer, index) => choices.push({label: offerLabel(offer), action: "offers", index: index}));
        }
        if (selected.scanId)
            choices.push({label: "Read scan", url: "https://archive.org/details/" + encodeURIComponent(selected.scanId)});
        if (workSelected)
            choices.push({label: readingAction || "Open Library", url: "https://openlibrary.org/works/" + selected.id});
        if (serialized)
            choices.push({label: selected.source === "anilist" ? "Volumes & chapters" : "Issues & volumes", action: "releases"});
        for (const link of bookLinks)
            choices.push({label: link.name, link: link});
        return choices;
    }
    function chooseReading(index) {
        const choice = readingChoices[index];
        if (!choice)
            return;
        if (choice.action === "offers")
            readOnline(choice.index || 0);
        else if (choice.action === "releases")
            showReleases();
        else if (choice.link)
            openLink(choice.link, selected);
        else
            Browser.open(choice.url, "books", "", host);
    }
    function resetOffers() {
        ++offersGeneration;
        onlineOffers = [];
        offersChecked = false;
        offersLoading = false;
        providerResolving = false;
        offerIndex = 0;
        offersError = "";
        onlineButton.currentIndex = 0;
        onlineButton.popup.close();
    }
    function offerLabel(offer) {
        return [offer.provider, offer.format || "Unknown format", offer.language, offer.size_bytes !== undefined && offer.size_bytes !== null ? torrentFind.sizeLabel(offer.size_bytes) : offer.size || ""].filter(Boolean).join(" · ");
    }
    function readOnline(index) {
        if (!workSelected || offersLoading || providerResolving)
            return;
        if (offersChecked) {
            if (onlineOffers[index])
                resolveOffer(onlineOffers[index]);
            return;
        }
        const generation = ++offersGeneration;
        offersLoading = true;
        offersError = "";
        service.request("providerOffers", {
            book: selected
        }, (result, failure) => {
            if (generation !== offersGeneration)
                return;
            offersLoading = false;
            if (failure) {
                offersError = failure;
                return;
            }
            onlineOffers = result.items || [];
            onlineButton.currentIndex = 0;
            offersChecked = true;
            offerIndex = 0;
            offersError = result.warning || (onlineOffers.length ? "" : "No matching online offers found.");
            if (onlineOffers.length === 1)
                resolveOffer(onlineOffers[0]);
            else if (onlineOffers.length > 1 && active)
                Qt.callLater(() => {
                    if (active && generation === offersGeneration)
                        onlineButton.popup.open();
                });
        }, 0);
    }
    function resolveOffer(offer) {
        if (!offer || offer.source !== "provider" || providerResolving)
            return;
        const generation = offersGeneration;
        providerResolving = true;
        offersError = "";
        service.request("providerResolve", {
            providerId: offer.providerId,
            ref: offer.ref,
            purpose: "read"
        }, (result, failure) => {
            if (generation !== offersGeneration)
                return;
            providerResolving = false;
            if (failure) {
                offersError = failure;
                return;
            }
            if (active)
                Browser.open(result.url, "books", "", root.host);
        });
    }
    function downloadOffer(offer) {
        findOffersError = "";
        service.startJob("providerDownload", {
            title: offer.title,
            offer: offer,
            book: selected
        });
        activity.showActivity();
    }
    function resetFindOffers() {
        ++findGeneration;
        findOffers = [];
        findOffersLoading = false;
        findOffersError = "";
        findOffersInfo = "";
    }
    function searchProviders(query) {
        const generation = ++findGeneration;
        findOffers = [];
        findOffersLoading = true;
        findOffersError = "";
        findOffersInfo = "";
        service.request("providerSearch", {
            query: query,
            page: 0,
            limit: 10
        }, (result, failure) => {
            if (generation !== findGeneration)
                return;
            findOffersLoading = false;
            if (failure) {
                findOffersError = failure;
                return;
            }
            findOffers = result.items || [];
            findOffersError = result.warning || "";
            if (!findOffers.length && !findOffersError)
                findOffersInfo = "No results from configured Books providers.";
        }, 0);
    }

    function dismissTransient() {
        if (activity.visible) {
            activity.close();
            return true;
        }
        for (const popup of [onlineButton.popup, listenButton.popup, searchMenu, sourceChoice.popup, sortFilter.popup, genreFilter.popup]) {
            if (popup.visible) {
                popup.close();
                return true;
            }
        }
        if (scanOpen) {
            scanDialog.close();
            return true;
        }
        if (tab === "releases" && releases.item?.clearFilter())
            return true;
        if (torrentFind.dismissTransient())
            return true;
        if (filtersOpen) {
            filtersOpen = false;
            return true;
        }
        if (search.text) {
            search.clear();
            return true;
        }
        if (searchOpen) {
            searchOpen = false;
            activate();
            return true;
        }
        if (tab !== "overview" && !selected.profile) {
            tab = "overview";
            return true;
        }
        return false;
    }
    onActiveChanged: {
        if (!active) {
            if (searchDelay.running)
                needsBrowse = true;
            if (detailDelay.running)
                needsDetails = true;
            pagination.stop();
            localBooks = null;
            searchDelay.stop();
            detailDelay.stop();
            activity.close();
            onlineButton.popup.close();
            listenButton.popup.close();
            filtersOpen = false;
            searchMenu.close();
            sourceChoice.popup.close();
            genreFilter.popup.close();
            sortFilter.popup.close();
            scanDialog.close();
        } else if (initialized) {
            if (reviewPending && localMode) {
                reviewPending = false;
                scanDialog.open();
            }
            if (needsLocalRefresh)
                refreshLocalLibrary();
            if (needsBrowse)
                browse(false, false);
            if (needsDetails)
                detailDelay.restart();
            pagination.restart();
            Qt.callLater(activate);
        }
    }
    function initialize() {
        service.request("init", {}, (result, failure) => {
            setupError = failure || "";
            links = result?.links || [];
            providerNames = !failure && result && result.providers || [];
            canDownloadOffers = !failure && !!result?.canDownload;
        });
    }
    Component.onCompleted: {
        initialize();
        // INI storage returns "true"/"false" strings once read from disk.
        gridMode = String(preferences.value("catalogue/grid", false)) === "true";
        service.request("local_list", {
            kind: "book"
        }, (result, failure) => {
            localMode = !failure && !!result && result.length > 0;
            initialized = true;
            if (localMode && active) {
                loading = false;
                needsBrowse = false;
                showLocalBooks(result);
            } else {
                browse(false, false);
            }
        });
    }
    onGridModeChanged: {
        activate();
        if (active)
            pagination.restart();
    }
    Timer {
        id: pagination
        interval: 120
        onTriggered: root.maybeLoadMore()
    }
    Timer {
        id: searchDelay
        interval: root.localMode ? 80 : 350
        onTriggered: root.applySearch()
    }

    RowLayout {
        objectName: "booksToolbar"
        parent: root.toolbarTarget || root
        width: parent.width
        height: root.toolbarHeight
        visible: root.active
        spacing: 8
        MovieTab {
            id: libraryTab
            objectName: "booksLibraryTab"
            iconName: "folder-open"
            text: "My Library"
            highlighted: root.localMode
            onClicked: {
                root.localMode = true;
                root.favorites = false;
                root.filtersOpen = false;
                root.tab = "overview";
                scanDialog.close();
                root.browse(false, false);
                if (root.reviewPending) {
                    root.reviewPending = false;
                    scanDialog.open();
                }
            }
        }
        MovieTab {
            id: browseTab
            objectName: "booksBrowseTab"
            iconName: "globe"
            text: "Browse"
            highlighted: !root.localMode && !root.favorites
            onClicked: {
                root.localMode = false;
                root.favorites = false;
                root.filtersOpen = false;
                root.tab = "overview";
                scanDialog.close();
                root.browse(false, false);
            }
        }
        MovieTab {
            id: favoritesTab
            objectName: "booksFavoritesTab"
            iconName: "star"
            text: "Favorites"
            highlighted: !root.localMode && root.favorites
            onClicked: {
                root.localMode = false;
                root.favorites = true;
                root.filtersOpen = false;
                root.tab = "overview";
                scanDialog.close();
                root.browse(false, false);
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
            visible: root.filtersOpen && root.browsing && !(root.manga && root.peopleSearch)
            Layout.fillWidth: true
            Layout.preferredWidth: filterFields.implicitWidth
            Layout.minimumWidth: 110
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
            ScrollBar.horizontal: MovieScrollBar {}
            Row {
                id: filterFields
                spacing: 8
                MovieChoice {
                    id: sourceChoice
                    objectName: "bookSource"
                    width: 184
                    model: ["Books", "Audiobooks", "Manga", "Comics", "Periodicals"]
                    Accessible.name: "Catalogue"
                    onActivated: index => root.changeSource(index)
                }
                MovieButton {
                    id: archiveOnly
                    objectName: "bookArchiveOnly"
                    visible: root.audioShelf || sourceChoice.currentIndex === 0
                    text: "Internet Archive only"
                    checkable: true
                    iconName: checked ? "check" : ""
                    onClicked: {
                        root.fieldIndex = 0;
                        root.applyFilters(Object.assign({}, root.audioShelf && !checked ? {} : root.filters, {scans: checked}));
                    }
                }
                MovieChoice {
                    id: sortFilter
                    visible: !root.audioShelf || root.archive
                    width: 138
                    readonly property var keys: root.manga ? ["", "popular", "rating", "newest", "oldest"] : ["", "trending", "newest", "oldest"]
                    model: root.manga ? ["Automatic", "Popularity", "Highest rated", "Newest first", "Oldest first"] : ["Automatic", "Trending", "Newest first", "Oldest first"]
                    Accessible.name: "Sort by"
                }
                MovieChoice {
                    id: genreFilter
                    objectName: "bookGenre"
                    visible: root.manga
                    width: 170
                    model: ["Any genre", "Action", "Adventure", "Comedy", "Drama", "Ecchi", "Fantasy", "Horror", "Mahou Shoujo", "Mecha", "Music", "Mystery", "Psychological", "Romance", "Sci-Fi", "Slice of Life", "Sports", "Supernatural", "Thriller"]
                    Accessible.name: "Genre"
                }
                MovieInput {
                    id: subjectFilter
                    objectName: "bookSubjectFilter"
                    visible: !root.manga && (!root.audioShelf || root.archive)
                    width: 170
                    placeholderText: "Subject"
                    Accessible.name: "Filter by subject"
                }
                MovieInput {
                    id: languageFilter
                    objectName: "bookLanguage"
                    visible: !root.manga && (!root.audioShelf || root.archive)
                    width: 105
                    placeholderText: "Language · eng"
                    maximumLength: 3
                    Accessible.name: "Filter by language code"
                }
                MovieInput {
                    id: minYear
                    visible: !root.audioShelf || root.archive
                    width: 84
                    placeholderText: "From year"
                    validator: IntValidator {
                        bottom: 1000
                        top: 2200
                    }
                    Accessible.name: "First published from year"
                }
                MovieInput {
                    id: maxYear
                    visible: !root.audioShelf || root.archive
                    width: 84
                    placeholderText: "To year"
                    validator: IntValidator {
                        bottom: 1000
                        top: 2200
                    }
                    Accessible.name: "First published through year"
                }
                MovieButton {
                    objectName: "resetBookFilters"
                    visible: !root.audioShelf || root.archive
                    text: "Reset"
                    onClicked: root.applyFilters({})
                }
                MovieButton {
                    objectName: "applyBookFilters"
                    visible: !root.audioShelf || root.archive
                    text: "Apply"
                    primary: true
                    onClicked: root.applyFilters({
                        scans: root.archive || undefined,
                        sort: sortFilter.keys[sortFilter.currentIndex],
                        genre: root.manga && genreFilter.currentIndex ? genreFilter.currentText : "",
                        subject: root.manga ? "" : subjectFilter.text.trim(),
                        language: root.manga ? "" : languageFilter.text.trim(),
                        minYear: minYear.text,
                        maxYear: maxYear.text
                    })
                }
            }
        }
        MovieInput {
            id: search
            clearable: true
            objectName: "bookSearch"
            visible: root.searchOpen
            Layout.preferredWidth: Math.min(320, root.width * 0.30)
            placeholderText: !root.browsing ? "Search titles and authors…" : root.fieldIndex ? "Search by " + root.fieldLabel.toLowerCase() + "…" : root.manga ? "Search manga…" : root.shelf ? "Search " + root.shelf + "…" : root.archive ? "Search Internet Archive…" : "Search books, authors, ISBNs…"
            Accessible.name: placeholderText
            onTextChanged: searchDelay.restart()
            onAccepted: root.applySearch()
        }
        MovieButton {
            id: searchMode
            property alias popup: searchMenu
            objectName: "bookSearchBy"
            visible: root.searchOpen && (root.browsing || root.searchLinks.length > 0)
            text: root.browsing ? root.fieldLabel : "Web"
            iconName: "chevron-down"
            highlighted: searchMenu.visible
            onClicked: searchMenu.visible ? searchMenu.close() : searchMenu.open()
            Menu {
                id: searchMenu
                popupType: Popup.Item
                closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                width: 260
                x: searchMode.width - width
                y: searchMode.height + 6
                padding: 6
                Repeater {
                    model: {
                        const rows = [];
                        if (root.browsing) {
                            rows.push({
                                label: "Search by"
                            });
                            root.searchFields.forEach((label, field) => rows.push({
                                    label,
                                    field
                                }));
                        }
                        if (root.searchLinks.length) {
                            rows.push({
                                label: "Search on another site",
                                divider: root.browsing
                            });
                            root.searchLinks.forEach(link => rows.push({
                                    label: link.name,
                                    link
                                }));
                        }
                        return rows;
                    }
                    MenuItem {
                        required property var modelData
                        readonly property bool field: modelData.field !== undefined
                        readonly property bool heading: !field && !modelData.link
                        implicitHeight: modelData.divider ? 46 : 36
                        topPadding: modelData.divider ? 14 : 4
                        hoverEnabled: true
                        enabled: field || (!heading && !!search.text.trim())
                        checked: field && modelData.field === root.fieldIndex
                        text: modelData.label
                        indicator: MovieIcon {
                            name: "check"
                            visible: parent.checked
                            color: MovieStyle.accent
                            x: parent.width - width - 12
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        contentItem: MovieText {
                            text: parent.text
                            color: !parent.enabled ? MovieStyle.muted : parent.highlighted || parent.checked ? MovieStyle.accent : MovieStyle.text
                            font.pixelSize: MovieStyle.fontSize - (parent.heading ? 2 : 0)
                            elide: Text.ElideRight
                            verticalAlignment: Text.AlignVCenter
                            leftPadding: 8
                        }
                        background: Rectangle {
                            color: parent.highlighted ? MovieStyle.raised : "transparent"
                            radius: MovieStyle.controlRadius
                            Rectangle {
                                visible: !!modelData.divider
                                y: 5
                                height: 1
                                width: parent.width
                                color: MovieStyle.border
                            }
                        }
                        onTriggered: {
                            if (modelData.link) {
                                root.openLink(modelData.link, {
                                    title: search.text.trim()
                                });
                                return;
                            }
                            root.fieldIndex = modelData.field;
                            if (root.manga && modelData.field > 0)
                                root.filtersOpen = false;
                            if (search.text.trim()) {
                                searchDelay.stop();
                                root.browse(false, false);
                            }
                            search.forceActiveFocus();
                        }
                    }
                }
                background: Rectangle {
                    color: MovieStyle.surface
                    border.color: MovieStyle.border
                    radius: MovieStyle.controlRadius
                }
            }
        }
        Item {
            Layout.minimumWidth: 28
            Layout.maximumWidth: 28
            Layout.preferredHeight: 28
            ActivityIndicator {
                anchors.fill: parent
                active: root.active
                spinnerName: "booksLoadingIndicator"
                jobs: service.jobs.concat(localService.jobs)
                tasks: [task(root.loading, "browse", "Loading books…"), task(releases.busy, "releases", "Loading releases…"), task(root.detailLoading, "details", "Loading book details…"), task(root.offersLoading || root.findOffersLoading, "offers", "Finding book offers…"), task(root.providerResolving, "provider", "Opening book provider…"), task(root.tab === "author" && root.authorLoading, "author", "Loading author…"), task(root.tab === "editions" && root.editionsLoading, "editions", "Loading editions…"), task(root.findLoading, "find", "Searching downloads…"), task(localService.pendingDownloads > 0, "download", "Downloading book…"), task(localService.pendingChanges > 0, "library", "Updating local library…"), task(service.startingJobs > 0, "queue", "Queuing download…"), task(scanPanel.scanning || scanPanel.matching || scanPanel.importing, "scan", "Scanning local books…")]
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "searchButton"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            highlighted: root.searchOpen
            iconName: "search"
            text: root.searchOpen ? "Close book search" : "Search books"
            onClicked: {
                root.searchOpen = !root.searchOpen;
                if (root.searchOpen)
                    search.forceActiveFocus();
                else
                    search.text = "";
            }
        }
        MovieIconButton {
            id: filterButton
            toolbar: true
            objectName: "filtersButton"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            iconName: "sliders-horizontal"
            text: "Book filters"
            visible: root.browsing && !(root.manga && root.peopleSearch)
            highlighted: root.filtersOpen || MovieStyle.filtersActive(root.filters, {})
            onClicked: root.filtersOpen = !root.filtersOpen
        }
        MovieIconButton {
            toolbar: true
            objectName: "booksRefreshButton"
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
                    root.browse(false, true);
                }
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "layoutButton"
            Layout.minimumWidth: 42
            Layout.maximumWidth: 42
            iconName: root.gridMode ? "panels-top-left" : "layout-grid"
            text: root.gridMode ? "Show cover rail" : "Show cover grid"
            onClicked: {
                root.gridMode = !root.gridMode;
                preferences.setValue("catalogue/grid", root.gridMode);
            }
        }
        MovieIconButton {
            toolbar: true
            objectName: "booksActivityButton"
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
            visible: !!(root.error || root.setupError)
            Layout.fillWidth: true
            MovieText {
                objectName: "booksError"
                text: root.error || root.setupError
                color: MovieStyle.danger
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                maximumLineCount: 2
            }
            MovieButton {
                text: "Retry"
                onClicked: {
                    if (root.setupError)
                        root.initialize();
                    root.browse(false, true);
                }
            }
        }
        Item {
            id: content
            Layout.fillWidth: true
            Layout.fillHeight: true
            GridView {
                id: grid
                reuseItems: true
                objectName: "catalogueGrid"
                visible: root.gridMode
                x: 0
                y: 0
                width: parent.width * 0.51
                height: parent.height
                clip: true
                model: catalogue
                cellWidth: Math.floor(width / Math.max(2, Math.floor(width / 155)))
                cellHeight: cellWidth * 1.5 + 48
                activeFocusOnTab: true
                keyNavigationEnabled: true
                keyNavigationWraps: false
                delegate: BookCard {
                    deferArtwork: gridWheel.fastScrolling
                    cacheService: bookArt
                    required property string payload
                    readonly property var modelData: JSON.parse(payload)
                    required property int index
                    width: grid.cellWidth - 8
                    height: grid.cellHeight - 8
                    book: modelData
                    highlighted: root.sameBook(root.selected, modelData)
                    onClicked: {
                        grid.forceActiveFocus();
                        grid.currentIndex = index;
                        root.selectBook(modelData);
                    }
                }
                onCurrentItemChanged: if (!root.updatingCatalogue && activeFocus && currentItem && !root.sameBook(currentItem.book, root.selected))
                    root.selectBook(currentItem.book)
                Keys.onReturnPressed: if (currentItem)
                    root.selectBook(currentItem.book)
                Keys.onEnterPressed: if (currentItem)
                    root.selectBook(currentItem.book)
                WheelScroll {
                    id: gridWheel
                    objectName: "gridWheel"
                    view: grid
                    smoothSteps: root.active
                    wheelStep: Math.max(360, grid.cellHeight * 1.25)
                }
                onContentYChanged: pagination.restart()
                ScrollBar.vertical: MovieScrollBar {}
            }
            ColumnLayout {
                id: detail
                x: root.gridMode ? parent.width * 0.55 : 16
                y: 0
                width: root.gridMode ? parent.width * 0.45 : Math.min(parent.width * 0.7, 1000)
                height: root.gridMode ? parent.height : parent.height - Math.min(300, parent.height * 0.34) - 16
                visible: !!root.selected.id && !root.selected.profile && root.tab !== "author"
                spacing: 8
                ColumnLayout {
                    id: detailText
                    Layout.fillWidth: true
                    spacing: 10
                    MovieText {
                        Layout.fillWidth: true
                        text: root.selected.title || ""
                        font.family: MovieStyle.fontFamily
                        font.pixelSize: root.fontSize(Math.min(58, detail.width / 12))
                        font.bold: true
                        wrapMode: Text.Wrap
                        maximumLineCount: 3
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 3
                        Repeater {
                            model: root.selected.authors || []
                            MovieButton {
                                required property var modelData
                                objectName: modelData.id ? "authorLink-" + modelData.id : ""
                                text: modelData.name || "Unknown author"
                                enabled: !!modelData.id
                                Accessible.name: "Open author " + text
                                onClicked: root.showAuthor(modelData)
                            }
                        }
                        MovieText {
                            visible: !(root.selected.authors || []).length
                            text: "Author unknown"
                            color: MovieStyle.muted
                        }
                    }
                    MovieText {
                        Layout.fillWidth: true
                        color: MovieStyle.muted
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        text: [root.selected.firstPublishYear || "", root.selected.editionCount ? root.selected.editionCount + " editions" : "", root.selected.languages && root.selected.languages.length ? root.selected.languages.slice(0, 3).map(root.languageLabel).join(" / ") : ""].filter(Boolean).join("   ·   ")
                    }
                    MovieText {
                        Layout.fillWidth: true
                        color: MovieStyle.muted
                        visible: !!root.selected.ratingCount
                        text: root.selected.ratingAverage !== null && root.selected.ratingAverage !== undefined ? root.selected.ratingAverage.toFixed(1) + " / 5   ·   " + Number(root.selected.ratingCount || 0).toLocaleString() + " ratings" : Number(root.selected.ratingCount || 0).toLocaleString() + " ratings"
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 6
                        MovieButton {
                            objectName: "openLocalBook"
                            visible: root.localFiles.length > 0
                            iconName: "folder-open"
                            text: "Open local book"
                            onClicked: External.launch(["xdg-open", root.localFiles[0].path], root.host)
                        }
                        SplitButton {
                            id: onlineButton
                            objectName: "readOnlineButton"
                            visible: root.workSelected || root.serialized
                            text: "Read online"
                            iconName: "book-open"
                            showLoading: false
                            busy: root.offersLoading || root.providerResolving
                            enabled: !busy && options.length > 0
                            options: root.readingChoices.map(choice => choice.label)
                            onTriggered: index => root.chooseReading(index)
                        }
                        SplitButton {
                            id: listenButton
                            objectName: "listenButton"
                            visible: root.audioBook
                            text: root.selected.source === "appleaudio" ? "Apple Books" : "Listen"
                            iconName: "headphones"
                            options: [text].concat(root.searchLinks.map(link => link.name))
                            onTriggered: index => {
                                if (index > 0)
                                    root.openLink(root.searchLinks[index - 1], root.selected);
                                else if (root.selected.source === "appleaudio")
                                    Browser.open(root.selected.storeUrl, "books", "", root.host);
                                else
                                    root.listen("");
                            }
                        }
                        MovieIconButton {
                            objectName: "aniListLink"
                            visible: root.selected.source === "anilist"
                            iconName: "globe"
                            text: "Open on AniList"
                            onClicked: Browser.open("https://anilist.co/manga/" + root.selected.id.split(":")[1], "books", "", root.host)
                        }
                        MovieIconButton {
                            objectName: "favoriteButton"
                            favoriteControl: true
                            favorite: !!root.personal.favorite
                            visible: root.workSelected || root.serialized || root.audioBook
                            onClicked: root.saveFavorite(!root.personal.favorite)
                        }
                        MovieIconButton {
                            visible: root.workSelected
                            iconName: "refresh-cw"
                            text: "Refresh book details"
                            onClicked: root.refreshBook()
                        }
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 2
                        MovieTab {
                            text: "Overview"
                            highlighted: root.tab === "overview"
                            onClicked: root.tab = "overview"
                        }
                        MovieTab {
                            objectName: "releasesTab"
                            visible: root.serialized || root.selected.source === "audiobooks"
                            text: root.selected.source === "audiobooks" ? "Chapters" : root.selected.source === "anilist" ? "Volumes & chapters" : "Issues & volumes"
                            highlighted: root.tab === "releases"
                            onClicked: root.showReleases()
                        }
                        MovieTab {
                            objectName: "editionsTab"
                            visible: root.workSelected
                            text: "Editions"
                            highlighted: root.tab === "editions"
                            onClicked: {
                                root.tab = "editions";
                                if (!root.editions.length)
                                    root.loadEditions(false);
                            }
                        }
                        MovieTab {
                            text: "Find"
                            highlighted: root.tab === "torrent"
                            onClicked: root.tab = "torrent"
                        }
                    }
                }
                RowLayout {
                    visible: !!root.detailError
                    Layout.fillWidth: true
                    MovieText {
                        text: root.detailError
                        color: MovieStyle.danger
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                    }
                    MovieButton {
                        text: "Retry details"
                        onClicked: root.refreshBook()
                    }
                }
                MovieText {
                    visible: !!root.offersError
                    Layout.fillWidth: true
                    text: root.offersError
                    color: MovieStyle.muted
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                }
                Loader {
                    id: releases
                    property bool requested: false
                    readonly property bool busy: !!item?.busy
                    active: requested
                    visible: root.tab === "releases"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    sourceComponent: ReleaseList {
                        worker: service
                        book: root.selected
                        active: root.active && root.tab === "releases" && (root.serialized || root.selected.source === "audiobooks")
                        onListenRequested: chapter => root.listen(chapter)
                        onOpenRequested: url => Browser.open(url, "books", "", root.host)
                        onSearchRequested: query => {
                            if (root.searchLinks.length)
                                root.openLink(root.searchLinks[0], {title: query});
                            else
                                Browser.open("https://archive.org/search?query=" + encodeURIComponent(query), "books", "", root.host);
                        }
                    }
                }
                ScrollArea {
                    id: overview
                    visible: root.tab === "overview"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: overview.availableWidth
                        spacing: 12
                        MovieText {
                            objectName: "bookDescription"
                            Layout.fillWidth: true
                            text: root.selected.description || root.selected.first_sentence || (root.detailLoading ? "Loading synopsis…" : "No synopsis available.")
                            wrapMode: Text.Wrap
                            font.pixelSize: root.fontSize(17)
                        }
                        Flow {
                            Layout.fillWidth: true
                            spacing: 5
                            visible: (root.selected.subjects || []).length > 0
                            Repeater {
                                model: (root.selected.subjects || []).slice(0, 10)
                                MovieButton {
                                    required property string modelData
                                    objectName: "bookSubject"
                                    text: modelData
                                    Accessible.name: "Filter by subject " + modelData
                                    onClicked: root.filterBySubject(modelData)
                                }
                            }
                            MovieText {
                                visible: (root.selected.subjectCount || 0) > 10
                                text: "+" + (root.selected.subjectCount - 10) + " more"
                                color: MovieStyle.muted
                            }
                        }
                        MovieText {
                            Layout.fillWidth: true
                            color: MovieStyle.muted
                            wrapMode: Text.Wrap
                            visible: (root.selected.languages || []).length > 0
                            text: "Languages: " + (root.selected.languages || []).map(root.languageLabel).join(", ")
                        }
                    }
                }
                TorrentSearch {
                    id: torrentFind
                    showStatus: false
                    useJobPanel: false
                    objectName: "booksFind"
                    service: localService
                    host: root.host
                    showLoading: false
                    visible: root.active && root.tab === "torrent"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    title: Object.assign({}, root.selected, {
                        kind: "book",
                        year: root.selected.firstPublishYear || "",
                        author: (root.selected.authors || [])[0] ? root.selected.authors[0].name : ""
                    })
                    extraSearchEnabled: root.canDownloadOffers
                    extraResults: root.findOffers
                    extraSearching: root.findOffersLoading
                    extraError: root.findOffersError
                    extraInfo: root.findOffersInfo
                    onExtraSearchRequested: query => root.searchProviders(query)
                    onExtraResultRequested: offer => root.downloadOffer(offer)
                    onOperationFailed: (title, message) => activity.reportError(title, message)
                    onContextReset: root.resetFindOffers()
                    onImported: {
                        service.request("local_files", {
                            title: Object.assign({}, root.selected, {
                                kind: "book"
                            })
                        }, (result, failure) => {
                            if (!failure)
                                root.localFiles = result;
                        });
                        if (root.localMode)
                            root.browse(false, false);
                    }
                }
                ColumnLayout {
                    id: editionPane
                    visible: root.tab === "editions"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 8
                    RowLayout {
                        Layout.fillWidth: true
                        MovieText {
                            Layout.fillWidth: true
                            text: root.selected.editionCount ? root.selected.editionCount + " editions" : "Editions"
                            font.bold: true
                        }
                    }
                    MovieText {
                        visible: !!root.editionsError
                        Layout.fillWidth: true
                        text: root.editionsError
                        color: MovieStyle.danger
                        wrapMode: Text.Wrap
                    }
                    ListView {
                        id: editionList
                        objectName: "editionList"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 6
                        model: root.tab === "editions" ? root.editions : []
                        WheelScroll {
                            view: editionList
                        }
                        ScrollBar.vertical: MovieScrollBar {}
                        delegate: Item {
                            id: editionRow
                            required property var modelData
                            width: editionList.width
                            height: Math.max(76, editionContent.implicitHeight + 12)
                            Accessible.name: [modelData.title, modelData.year, (modelData.languages || []).map(root.languageLabel).join(", "), (modelData.publishers || []).join(", "), (modelData.isbn || []).join(", ")].filter(Boolean).join(". ")
                            RowLayout {
                                anchors.fill: parent
                                spacing: 10
                                Rectangle {
                                    Layout.preferredWidth: 44
                                    Layout.preferredHeight: 62
                                    color: MovieStyle.surface
                                    radius: 3
                                    CrossfadeImage {
                                        cacheService: bookArt
                                        anchors.fill: parent
                                        anchors.margins: 2
                                        source: editionRow.modelData.cover || ""
                                        fillMode: Image.PreserveAspectFit
                                        imageWidth: 100
                                    }
                                }
                                ColumnLayout {
                                    id: editionContent
                                    Layout.fillWidth: true
                                    spacing: 3
                                    MovieText {
                                        Layout.fillWidth: true
                                        text: editionRow.modelData.title
                                        font.bold: true
                                        wrapMode: Text.Wrap
                                        maximumLineCount: 2
                                    }
                                    MovieText {
                                        Layout.fillWidth: true
                                        color: MovieStyle.muted
                                        wrapMode: Text.Wrap
                                        text: [editionRow.modelData.year || editionRow.modelData.publishDate, (editionRow.modelData.languages || []).map(root.languageLabel).join(" / "), (editionRow.modelData.publishers || []).join(", "), editionRow.modelData.format, editionRow.modelData.pages ? editionRow.modelData.pages + " pages" : ""].filter(Boolean).join("   ·   ")
                                    }
                                    MovieText {
                                        Layout.fillWidth: true
                                        color: MovieStyle.muted
                                        text: "ISBN " + (editionRow.modelData.isbn || []).join(" · ")
                                        visible: (editionRow.modelData.isbn || []).length > 0
                                        wrapMode: Text.Wrap
                                    }
                                }
                            }
                            Rectangle {
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                height: 1
                                color: MovieStyle.border
                            }
                        }
                        footer: ColumnLayout {
                            width: editionList.width
                            spacing: 6
                            MovieText {
                                visible: !root.editionsLoading && !root.editionsError && !root.editions.length
                                text: "No edition records are available for this work."
                                color: MovieStyle.muted
                            }
                            MovieButton {
                                visible: !!root.editionsNext
                                enabled: !root.editionsLoading
                                text: root.editionsLoading ? "Loading editions…" : "Load more editions"
                                onClicked: root.loadEditions(true)
                            }
                        }
                    }
                }
            }
            ColumnLayout {
                id: authorPane
                x: root.gridMode ? parent.width * 0.55 : 16
                y: 0
                width: root.gridMode ? parent.width * 0.45 : Math.min(parent.width * 0.7, 1000)
                height: root.gridMode ? parent.height : parent.height - Math.min(300, parent.height * 0.34) - 16
                visible: root.tab === "author"
                spacing: 10
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 112
                    spacing: 12
                    MovieIconButton {
                        iconName: "chevron-left"
                        visible: !root.selected.profile
                        text: "Back to book"
                        Accessible.name: "Back to selected book"
                        onClicked: root.tab = "overview"
                    }
                    Rectangle {
                        Layout.preferredWidth: 78
                        Layout.preferredHeight: 96
                        color: MovieStyle.surface
                        radius: 5
                        CrossfadeImage {
                            cacheService: bookArt
                            anchors.fill: parent
                            anchors.margins: 2
                            source: root.authorDetails.image || ""
                            fillMode: Image.PreserveAspectFit
                            imageWidth: 180
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        MovieText {
                            Layout.fillWidth: true
                            text: root.authorDetails.name || root.author.name || "Unknown author"
                            font.family: MovieStyle.fontFamily
                            font.pixelSize: root.fontSize(23)
                            font.bold: true
                            wrapMode: Text.Wrap
                            maximumLineCount: 2
                        }
                        MovieText {
                            Layout.fillWidth: true
                            text: [root.authorDetails.birthDate, root.authorDetails.deathDate ? "– " + root.authorDetails.deathDate : ""].filter(Boolean).join("   ·   ")
                            color: MovieStyle.muted
                            wrapMode: Text.Wrap
                        }
                    }
                }
                MovieText {
                    visible: !!root.authorError
                    Layout.fillWidth: true
                    text: root.authorError
                    color: MovieStyle.danger
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                }
                ScrollArea {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(112, authorPane.height * 0.27)
                    clip: true
                    contentWidth: availableWidth
                    MovieText {
                        width: parent.width
                        text: root.authorDetails.biography || (root.authorLoading ? "Loading biography…" : "No biography available.")
                        wrapMode: Text.Wrap
                    }
                }
                MovieText {
                    text: root.selected.profile ? (root.author.source === "anilist" ? "Manga credits" : "Works") : "Other works"
                    font.bold: true
                }
                MovieText {
                    Layout.fillWidth: true
                    visible: !root.authorLoading && !root.authorError && !root.authorWorks.length && !root.authorNext
                    text: root.author.source === "anilist" ? "No manga credits listed." : "No works match this selection."
                    color: MovieStyle.muted
                }
                GridView {
                    id: authorGrid
                    reuseItems: true
                    objectName: "authorWorksGrid"
                    Keys.onReturnPressed: if (currentItem)
                        root.selectBook(currentItem.book)
                    Keys.onEnterPressed: if (currentItem)
                        root.selectBook(currentItem.book)
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    model: authorCatalogue
                    cellWidth: width / Math.max(2, Math.floor(width / 145))
                    cellHeight: cellWidth * 1.5 + 48
                    activeFocusOnTab: true
                    keyNavigationEnabled: true
                    keyNavigationWraps: false
                    delegate: BookCard {
                        deferArtwork: authorGridWheel.fastScrolling
                        cacheService: bookArt
                        required property string payload
                        readonly property var modelData: JSON.parse(payload)
                        required property int index
                        highlighted: authorGrid.activeFocus && authorGrid.currentIndex === index
                        width: authorGrid.cellWidth - 8
                        height: authorGrid.cellHeight - 8
                        book: modelData
                        onClicked: root.selectBook(modelData)
                    }
                    WheelScroll {
                        id: authorGridWheel
                        view: authorGrid
                        smoothSteps: root.active
                        wheelStep: Math.max(360, authorGrid.cellHeight * 1.25)
                    }
                    ScrollBar.vertical: MovieScrollBar {}
                    footer: MovieButton {
                        visible: !!root.authorNext
                        enabled: !root.authorLoading
                        text: root.authorLoading ? "Loading works…" : "Load more works"
                        onClicked: root.loadAuthorWorks(true)
                    }
                }
            }
            ListView {
                id: rail
                reuseItems: true
                objectName: "catalogueRail"
                visible: !root.gridMode && (root.tab !== "author" || !!root.selected.profile)
                anchors.bottom: parent.bottom
                width: parent.width
                height: Math.min(300, parent.height * 0.34)
                orientation: ListView.Horizontal
                spacing: 12
                clip: true
                model: catalogue
                activeFocusOnTab: true
                keyNavigationEnabled: true
                keyNavigationWraps: false
                delegate: BookCard {
                    deferArtwork: railWheel.fastScrolling
                    cacheService: bookArt
                    required property string payload
                    readonly property var modelData: JSON.parse(payload)
                    required property int index
                    width: Math.min(170, (rail.height - 60) / 1.45)
                    height: rail.height
                    book: modelData
                    highlighted: root.sameBook(root.selected, modelData)
                    onClicked: {
                        rail.forceActiveFocus();
                        rail.currentIndex = index;
                        root.selectBook(modelData);
                    }
                }
                onCurrentItemChanged: if (!root.updatingCatalogue && activeFocus && currentItem && !root.sameBook(currentItem.book, root.selected))
                    root.selectBook(currentItem.book)
                Keys.onReturnPressed: if (currentItem)
                    root.selectBook(currentItem.book)
                Keys.onEnterPressed: if (currentItem)
                    root.selectBook(currentItem.book)
                onContentXChanged: pagination.restart()
                WheelScroll {
                    id: railWheel
                    view: rail
                    smoothSteps: root.active
                    orientation: Qt.Horizontal
                    verticalToHorizontal: true
                    wheelStep: 360
                }
                ScrollBar.horizontal: MovieScrollBar {}
            }
            MovieText {
                anchors.centerIn: parent
                width: Math.min(420, parent.width - 56)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                visible: !root.books.length
                text: root.loading || root.error ? "" : root.localMode ? "No local books yet." : root.favorites ? "No saved favorites yet." : root.peopleSearch ? "No matching profiles." : root.archive ? "No public scans match. Try a different search or switch to Books." : root.shelf ? "No " + root.shelf + " match this search." : root.manga ? "No manga match this search." : "No books match this search."
                color: MovieStyle.muted
            }
        }
    }
}
