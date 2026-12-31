import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtMultimedia
import "../../ui"
import "../movies"
import "../music"

ColumnLayout {
    id: mixer
    objectName: "ambientMixer"
    property var worker
    property var host
    property var levels: Array(10).fill(0)
    property var online: []
    property var cafe: null
    property bool freesound: false
    property var pins: []
    property bool pinBusy: false
    function isPinned(clip) {
        return pins.some(p => p.source === clip.source && p.id === clip.id);
    }
    function withPins(clips) {
        const extra = pins.filter(p => !clips.some(c => c.source === p.source && c.id === p.id));
        return clips.concat(extra.map(p => Object.assign({}, p, {level: 0})));
    }
    function changeRecording(clip, add) {
        if (pinBusy || !clip)
            return;
        pinBusy = true;
        worker.request("ambient-pin", {clip: clip, pinned: add}, (result, failure) => {
            pinBusy = false;
            error = failure || "";
            if (failure)
                return;
            pins = result.pins;
            if (add) {
                if (!hasClip(clip))
                    online = online.concat([Object.assign({}, clip, {level: 50})]);
                Qt.callLater(viewport.revealLastLayer);
                recordingAdded();
            } else {
                online = online.filter(c => c.source !== clip.source || c.id !== clip.id);
                if (!total)
                    running = false;
            }
        });
    }
    property var saved: []
    property bool running: false
    property bool busy: false
    property string error: ""
    readonly property var sounds: [
        ["Rain", "Soft showers", "weather-rain"],
        ["Ocean", "Rolling surf", "droplet"],
        ["Wind", "Low gusts", "wind"],
        ["Fire", "Wood crackle", "flame"],
        ["Brown noise", "Deep rumble", "volume-1"],
        ["White noise", "Steady hiss", "weather-snow"],
        ["Pink noise", "Balanced hiss", "headphones"],
        ["Fan", "Gentle whir", "fan"],
        ["Train", "Wheels on rails", "train"],
        ["Thunder", "Distant rolls", "weather-storm"]
    ]
    readonly property int activeOnline: online.filter(c => c.level > 0).length
    readonly property int total: levels.reduce((sum,n) => sum+n,0) + online.reduce((sum,c) => sum+c.level,0)
    property string selectedName: ""
    spacing: 12
    readonly property bool compact: parent?.compact ?? false

    function selectMix(index) {
        const mix = saved[index];
        running = false;
        error = "";
        selectedName = mix?.name || "";
        levels = mix ? mix.levels.slice(0, sounds.length) : Array(sounds.length).fill(0);
        // Older Lurkle mixes store Café in the eleventh level.
        const clips = mix ? mix.online.slice() : [];
        if (mix?.levels[10] && !clips.some(c => c.url === cafe.url))
            clips.unshift(Object.assign({}, cafe, {level: mix.levels[10]}));
        online = withPins(clips);
        running = !!mix;
    }
    signal recordingAdded()
    property int searchGeneration: 0
    property var results: []
    property string searchMessage: ""
    readonly property bool searching: parent?.searching ?? false
    property int previewIndex: -1
    property int previewGeneration: 0
    readonly property bool previewPlaying: !!preview.item?.playing
    function stopPreview() {
        ++previewGeneration;
        previewIndex = -1;
        preview.active = false;
    }
    function togglePreview(index) {
        const stop = previewIndex === index;
        stopPreview();
        if (stop)
            return;
        searchMessage = "";
        previewIndex = index;
        const ticket = previewGeneration;
        worker.request("ambient-recording", {clip: results[index]}, (result, failure) => {
            if (ticket !== previewGeneration)
                return;
            if (failure) {
                searchMessage = failure;
                stopPreview();
                return;
            }
            preview.active = true;
            preview.item.source = result.url;
        });
    }
    onVisibleChanged: if (!visible) stopPreview()
    Loader {
        id: preview
        active: false
        sourceComponent: SoundEffect {
            volume: 0.375
            loops: 1
            onStatusChanged: {
                if (status === SoundEffect.Ready)
                    play();
                else if (status === SoundEffect.Error) {
                    mixer.searchMessage = "Could not play this recording.";
                    mixer.stopPreview();
                }
            }
            onPlayingChanged: if (!playing && mixer.previewIndex >= 0 && preview.item === this)
                mixer.stopPreview()
        }
    }
    function cancelSearch() {
        stopPreview();
        searchDelay.stop();
        ++searchGeneration;
        results = [];
        searchMessage = "";
    }
    function search(query, source, immediate) {
        cancelSearch();
        if (!query)
            return;
        searchMessage = "Searching…";
        searchDelay.args = {query: query, source: source};
        if (immediate)
            searchDelay.submit();
        else
            searchDelay.restart();
    }
    Timer {
        id: searchDelay
        interval: 350
        property var args
        onTriggered: submit()
        function submit() {
            const generation = mixer.searchGeneration;
            mixer.worker.request("ambient-search", args, (result, failure) => {
                if (generation !== mixer.searchGeneration)
                    return;
                mixer.results = result?.items || [];
                mixer.searchMessage = failure || (mixer.results.length ? "" : "No compatible recordings found.");
            });
        }
    }
    function store(name, remove, done) {
        busy = true;
        const args = {name: name};
        if (!remove) {
            const coffee = online.find(c => c.url === cafe?.url);
            args.levels = levels.concat([coffee?.level || 0]);
            args.online = online.filter(c => c.level > 0 && c !== coffee);
        }
        worker.request("ambient-save", args, (result, failure) => {
            loaded(result, failure);
            if (!failure) {
                selectedName = remove ? "" : name;
                done();
            }
        });
    }
    function loaded(result, failure) {
        busy = false;
        error = failure || "";
        if (!failure) {
            saved = result.items;
            cafe = result.cafe;
            if (result.pins) {
                pins = result.pins;
                freesound = result.freesound;
                online = withPins(online);
            }
        }
    }
    function adjust(i,n) {
        if (i < sounds.length) {
            const next = levels.slice();
            next[i] = n;
            levels = next;
        } else {
            online = online.map((c,k) => k === i - sounds.length ? Object.assign({},c,{level:n}) : c);
        }
        if (!total)
            running = false;
    }
    function hasClip(c) {
        return online.some(x => x.source === c.source && x.id === c.id);
    }
    function credit(c) {
        const link = c.source === "commons" ? "https://commons.wikimedia.org/?curid="+c.id : "https://freesound.org/people/"+encodeURIComponent(c.artist)+"/sounds/"+c.id+"/";
        Browser.open(link, "radio", "", host);
    }
    Component.onCompleted: worker.request("ambient-list", {}, loaded)

    MovieText {
        Layout.fillWidth: true
        visible: !!text
        text: mixer.error
        wrapMode: Text.Wrap
        color: MovieStyle.danger
    }
    Flickable {
        id: viewport
        function revealLastLayer() {
            contentY = Math.max(0, contentHeight - height);
        }
        visible: !mixer.searching
        Layout.fillHeight: true
        Layout.fillWidth: true
        clip: true
        contentHeight: grid.implicitHeight
        ScrollBar.vertical: MovieScrollBar {}
        WheelScroll { view: viewport }
        ColumnLayout {
            id: grid
            width: viewport.width
            spacing: 2
            Repeater {
                // Retain existing SoundEffects when another recording is added.
                model: ListModel {
                    readonly property int target: mixer.sounds.length + mixer.online.length
                    function resize() {
                        while (count < target) append({slot: count});
                        if (count > target) remove(target,count-target);
                    }
                    onTargetChanged: resize()
                    Component.onCompleted: resize()
                }
                delegate: Rectangle {
                    id: layer
                    objectName: "ambientLayer" + index
                    required property int slot
                    readonly property int index: slot
                    readonly property var clip: index < mixer.sounds.length ? null : mixer.online[index - mixer.sounds.length]
                    readonly property string label: index < mixer.sounds.length ? mixer.sounds[index][0] : clip?.name || ""
                    readonly property int level: index < mixer.sounds.length ? mixer.levels[index] || 0 : clip?.level || 0
                    readonly property string key: index < mixer.sounds.length ? String(index) : clip?.url || ""
                    readonly property bool playing: sound.playing
                    property bool pending: false
                    property bool ready: false
                    property int generation: 0
                    Layout.fillWidth: true
                    Layout.preferredHeight: mixer.compact ? MovieStyle.controlHeight + 8 : 78
                    radius: 6
                    color: playing ? MovieStyle.accentSurface : hover.hovered ? "#18ffffff" : "transparent"
                    HoverHandler { id: hover }
                    function sync() {
                        if (!ready)
                            return;
                        if (!mixer.running || !level || !key) {
                            sound.stop();
                        } else if (sound.source.toString()) {
                            sound.play();
                        } else if (!pending) {
                            pending = true;
                            const ticket = ++generation;
                            mixer.worker.request(clip ? "ambient-recording" : "ambient-loop", clip ? {clip: clip} : {index:index}, (result, failure) => {
                                if (!layer || ticket !== generation)
                                    return;
                                pending = false;
                                if (failure) {
                                    mixer.error = label + " · " + failure;
                                    return;
                                }
                                sound.source = result.url;
                                sync();
                            }, clip ? 300000 : 90000);
                        }
                    }
                    onKeyChanged: {
                        if (!ready) return;
                        generation++;
                        pending = false;
                        sound.stop();
                        sound.source = "";
                        sync();
                    }
                    readonly property bool audible: mixer.running && level > 0
                    onAudibleChanged: sync()
                    Component.onCompleted: { ready = true; sync(); }
                    Component.onDestruction: { ready = false; generation++; }
                    SoundEffect {
                        id: sound
                        loops: SoundEffect.Infinite
                        volume: 0.75 * layer.level / Math.max(100,mixer.total)
                        onStatusChanged: if (status === SoundEffect.Error)
                            mixer.error = "Could not play " + layer.label
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: 12
                        anchors.topMargin: mixer.compact ? 4 : 12
                        anchors.bottomMargin: anchors.topMargin
                        spacing: 12
                        Item {
                            Layout.preferredWidth: MovieStyle.controlHeight
                            Layout.preferredHeight: MovieStyle.controlHeight
                            MovieIconButton {
                                objectName: "ambientRemove:" + layer.index
                                visible: !!layer.clip
                                enabled: !mixer.pinBusy
                                text: "Remove " + layer.label
                                iconName: "x"
                                onClicked: mixer.changeRecording(layer.clip, false)
                            }
                        }
                        Rectangle {
                            visible: !mixer.compact
                            Layout.preferredWidth: 54
                            Layout.preferredHeight: 54
                            color: MovieStyle.surface
                            radius: 4
                            MovieIcon {
                                anchors.centerIn: parent
                                width: 24
                                height: 24
                                name: layer.index < mixer.sounds.length ? mixer.sounds[layer.index][2] : "globe"
                                color: MovieStyle.muted
                            }
                        }
                        GridLayout {
                            id: info
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            columns: mixer.compact ? 2 : 1
                            rowSpacing: 5
                            columnSpacing: 12
                            MovieText {
                                Layout.fillWidth: !mixer.compact
                                Layout.maximumWidth: mixer.compact ? info.width * 0.6 : Infinity
                                text: layer.label
                                font.bold: true
                                font.pixelSize: MovieStyle.fontSize * 1.2
                                elide: Text.ElideRight
                            }
                            MovieText {
                                Layout.fillWidth: true
                                text: layer.pending ? "Loading…" : layer.clip ? layer.clip.artist + " · " + layer.clip.license : layer.index < mixer.sounds.length ? mixer.sounds[layer.index][1] : ""
                                color: MovieStyle.muted
                                elide: Text.ElideRight
                            }
                        }
                        MovieIconButton {
                            visible: !!layer.clip
                            iconName: "link"
                            text: layer.clip ? layer.clip.artist + " · " + layer.clip.license + " · View source" : ""
                            onClicked: mixer.credit(layer.clip)
                        }
                        MusicSlider {
                            Layout.preferredWidth: Math.min(220, mixer.width * 0.25)
                            enabled: layer.index < mixer.sounds.length || layer.level > 0 || mixer.activeOnline < 12
                            Accessible.name: layer.label
                            to: 100
                            stepSize: 1
                            value: layer.level
                            onMoved: mixer.adjust(layer.index, Math.round(value))
                        }
                        MovieText {
                            Layout.preferredWidth: 48
                            horizontalAlignment: Text.AlignRight
                            text: layer.level + "%"
                            color: layer.level ? MovieStyle.text : MovieStyle.muted
                        }
                    }
                }
            }
        }
    }
    MovieText {
        Layout.fillWidth: true
        visible: mixer.searching && !!text
        text: mixer.searchMessage
        color: MovieStyle.muted
        wrapMode: Text.Wrap
    }
    ListView {
        id: recordings
        objectName: "ambientResults"
        visible: mixer.searching
        Layout.fillWidth: true
        Layout.fillHeight: true
        model: mixer.results
        clip: true
        spacing: 2
        ScrollBar.vertical: MovieScrollBar {}
        WheelScroll { view: recordings }
        delegate: Rectangle {
            id: result
            required property var modelData
            required property int index
            readonly property bool added: mixer.hasClip(modelData)
            readonly property bool previewing: mixer.previewIndex === index
            width: recordings.width
            height: mixer.compact ? MovieStyle.controlHeight + 8 : 78
            radius: 6
            color: previewing ? MovieStyle.accentSurface : hover.hovered ? "#18ffffff" : "transparent"
            HoverHandler { id: hover }
            RowLayout {
                anchors.fill: parent
                anchors.margins: 12
                anchors.topMargin: mixer.compact ? 4 : 12
                anchors.bottomMargin: anchors.topMargin
                spacing: 12
                MovieIconButton {
                    objectName: "ambientPreview:" + result.index
                    iconName: result.previewing ? "square" : "play"
                    text: (result.previewing ? "Stop preview of " : "Preview ") + result.modelData.name
                    onClicked: mixer.togglePreview(result.index)
                }
                GridLayout {
                    id: details
                    Layout.fillWidth: true
                    columns: mixer.compact ? 2 : 1
                    rowSpacing: 5
                    columnSpacing: 12
                    MovieText {
                        Layout.fillWidth: !mixer.compact
                        Layout.maximumWidth: mixer.compact ? details.width * 0.6 : Infinity
                        text: result.modelData.name
                        font.bold: true
                        font.pixelSize: MovieStyle.fontSize * 1.2
                        elide: Text.ElideRight
                    }
                    MovieText {
                        Layout.fillWidth: true
                        text: result.previewing && !mixer.previewPlaying ? "Loading preview…" : result.modelData.artist + " · " + result.modelData.license + " · " + Math.round(result.modelData.duration) + " s"
                        color: MovieStyle.muted
                        elide: Text.ElideRight
                    }
                }
                MovieIconButton {
                    text: "View recording source"
                    iconName: "link"
                    onClicked: mixer.credit(result.modelData)
                }
                MovieIconButton {
                    objectName: "ambientAdd:" + result.index
                    enabled: !result.added && !mixer.pinBusy && mixer.pins.length < 12 && mixer.activeOnline < 12
                    iconName: result.added ? "check" : "plus"
                    text: result.added ? "Already in mixer" : mixer.pins.length >= 12 || mixer.activeOnline >= 12 ? "Remove a recording to add another" : "Add recording"
                    onClicked: {
                        mixer.stopPreview();
                        mixer.changeRecording(result.modelData, true);
                    }
                }
            }
        }
    }
}
