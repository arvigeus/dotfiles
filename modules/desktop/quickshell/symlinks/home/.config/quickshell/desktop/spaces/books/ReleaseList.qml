import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../ui"
import "../movies"

ColumnLayout {
    id: root

    required property var worker
    required property var book
    required property bool active
    readonly property string bookId: book.id || ""
    property string loadedId: ""
    property bool loading: false
    readonly property bool busy: active && loading
    property int generation: 0
    property var rows: []
    property string series: ""
    property string warning: ""
    readonly property bool audioBook: book.source === "audiobooks"
    signal listenRequested(string chapter)
    signal openRequested(string url)
    signal searchRequested(string query)

    function load(refresh) {
        if (!active || loading || !bookId || (!audioBook && !refresh && loadedId === bookId))
            return;
        loadedId = bookId;
        loading = true;
        warning = "";
        const token = ++generation;
        worker.request(audioBook ? "chapters" : "releases", {book: book, refresh: refresh}, (result, failure) => {
            if (token !== generation)
                return;
            loading = false;
            warning = failure || result.warning || "";
            if (!failure) {
                series = result.series || "";
                rows = audioBook ? result.songs.map((song, index) => ({
                    label: song.title,
                    title: "Chapter " + (index + 1),
                    source: song.resume ? "Resume at " + Math.floor(song.resume / 60) + ":" + String(Math.floor(song.resume % 60)).padStart(2, "0") : "LibriVox",
                    chapter: song.id
                })) : result.items;
            }
        });
    }

    function clearFilter() {
        if (!query.text)
            return false;
        query.clear();
        return true;
    }

    function activate(row) {
        if (row.chapter)
            listenRequested(row.chapter);
        else if (row.url)
            openRequested(row.url);
        else
            searchRequested(series + " " + row.label);
    }

    onBookIdChanged: {
        ++generation;
        loading = false;
        loadedId = "";
        rows = [];
        warning = "";
        if (query)
            query.clear();
        Qt.callLater(load, false);
    }
    onActiveChanged: if (active)
        Qt.callLater(load, false)

    RowLayout {
        MovieInput {
            id: query
            objectName: "releaseFilter"
            Layout.fillWidth: true
            placeholderText: root.audioBook ? "Filter chapters…" : "Filter releases…"
            Accessible.name: root.audioBook ? "Filter chapters" : "Filter releases"
            Keys.onDownPressed: list.forceActiveFocus()
            onAccepted: if (list.count)
                root.activate(list.model[Math.max(0, list.currentIndex)])
        }
        MovieIconButton {
            text: root.audioBook ? "Refresh chapters" : "Refresh releases"
            iconName: "refresh-cw"
            enabled: !root.loading
            onClicked: root.load(true)
        }
    }
    MovieText {
        Layout.fillWidth: true
        visible: !!text
        text: root.warning
        wrapMode: Text.Wrap
        color: MovieStyle.muted
    }
    ListView {
        id: list
        objectName: "releaseList"
        Layout.fillWidth: true
        Layout.fillHeight: true
        clip: true
        spacing: 6
        activeFocusOnTab: true
        keyNavigationEnabled: true
        readonly property string term: query.text.trim().toLowerCase()
        model: !term ? root.rows : root.rows.filter(row => [row.label, row.title, row.source].join(" ").toLowerCase().includes(term))
        onModelChanged: currentIndex = count ? 0 : -1
        Keys.onReturnPressed: if (currentItem)
            root.activate(currentItem.modelData)
        Keys.onEnterPressed: if (currentItem)
            root.activate(currentItem.modelData)
        WheelScroll {
            view: list
        }
        ScrollBar.vertical: MovieScrollBar {}
        delegate: MovieButton {
            id: release
            required property var modelData
            required property int index
            width: list.width - 12
            highlighted: list.activeFocus && list.currentIndex === index
            text: [modelData.label, modelData.title, modelData.source].filter(Boolean).join(" · ")
            Accessible.name: (modelData.chapter ? "Listen to " : modelData.url ? "Read " : "Search for ") + text
            onClicked: root.activate(modelData)
            contentItem: RowLayout {
                ColumnLayout {
                    Layout.fillWidth: true
                    MovieText {
                        Layout.fillWidth: true
                        font.bold: true
                        text: release.modelData.label
                        elide: Text.ElideRight
                    }
                    MovieText {
                        Layout.fillWidth: true
                        color: MovieStyle.muted
                        text: [release.modelData.title, release.modelData.url || release.modelData.chapter ? release.modelData.source : "Missing release"].filter(Boolean).join("   ·   ")
                        elide: Text.ElideRight
                    }
                }
                MovieIcon {
                    name: release.modelData.chapter ? "play" : release.modelData.url ? "book-open" : "search"
                    color: MovieStyle.accent
                    Layout.preferredWidth: 20
                    Layout.preferredHeight: 20
                }
            }
        }
        footer: MovieText {
            visible: !root.loading && !list.count
            text: root.audioBook ? (list.term ? "No matching chapters." : "No chapters found.") : list.term ? "No matching releases." : "No releases found."
            color: MovieStyle.muted
        }
    }
}
