import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../ui"
import "../movies"

Popup {
    id: guide
    objectName: "televisionGuide"

    required property var worker
    property int generation: 0
    property string heading: ""
    property string status: ""
    property var programmes: []
    property double now: 0

    function show(channel, stream) {
        const token = ++generation;
        heading = [channel.name, stream.feed].filter(Boolean).join("  ·  ");
        programmes = [];
        status = "Loading schedule…";
        open();
        worker.request("schedule", {
            channelId: channel.id,
            feedId: stream.feedId || ""
        }, (rows, failure) => {
            if (token !== generation)
                return;
            now = Date.now() / 1000;
            programmes = rows || [];
            if (!programmes.length) {
                close();
                return;
            }
            status = "";
            list.currentIndex = 0;
            list.positionViewAtBeginning();
        });
    }

    modal: true
    focus: true
    anchors.centerIn: parent
    width: Math.min(680, parent.width - 40)
    height: Math.min(640, parent.height - 40)
    padding: 20
    onOpened: list.forceActiveFocus()
    onClosed: ++generation
    background: Rectangle {
        color: MovieStyle.surface
        radius: MovieStyle.controlRadius
        border.color: MovieStyle.border
    }
    Timer {
        interval: 30000
        running: guide.visible && guide.programmes.length > 0
        repeat: true
        onTriggered: guide.now = Date.now() / 1000
    }
    contentItem: ColumnLayout {
        spacing: 12
        RowLayout {
            MovieText {
                Layout.fillWidth: true
                text: guide.heading
                font.bold: true
                font.pixelSize: MovieStyle.fontSize * 1.3
                elide: Text.ElideRight
            }
            MovieIconButton {
                iconName: "x"
                text: "Close schedule"
                onClicked: guide.close()
            }
        }
        MovieText {
            visible: !!text
            text: guide.status
            color: MovieStyle.muted
            Layout.fillWidth: true
            wrapMode: Text.Wrap
        }
        ListView {
            id: list
            objectName: "televisionProgrammes"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 6
            model: guide.programmes
            keyNavigationEnabled: true
            WheelScroll { view: list }
            ScrollBar.vertical: MovieScrollBar {}
            delegate: Rectangle {
                id: entry
                required property var modelData
                required property int index
                readonly property bool current: modelData.start <= guide.now && modelData.stop > guide.now
                width: list.width - 12
                height: details.implicitHeight + 24
                color: current ? MovieStyle.accentSurface : "transparent"
                radius: 6
                border.color: ListView.isCurrentItem ? MovieStyle.accent : "transparent"
                ColumnLayout {
                    id: details
                    anchors.fill: parent
                    anchors.margins: 12
                    MovieText {
                        text: (entry.current ? "Now   ·   " : "") + Qt.formatDateTime(new Date(entry.modelData.start * 1000), "ddd d MMM   HH:mm") + " – " + Qt.formatTime(new Date(entry.modelData.stop * 1000), "HH:mm")
                        color: entry.current ? MovieStyle.accent : MovieStyle.muted
                    }
                    MovieText {
                        Layout.fillWidth: true
                        text: [entry.modelData.title, entry.modelData.subtitle].filter(Boolean).join("  ·  ")
                        wrapMode: Text.Wrap
                        font.bold: true
                    }
                    Rectangle {
                        visible: entry.current
                        Layout.fillWidth: true
                        implicitHeight: 3
                        color: MovieStyle.border
                        Rectangle {
                            height: parent.height
                            width: entry.current ? parent.width * (guide.now - entry.modelData.start) / (entry.modelData.stop - entry.modelData.start) : 0
                            color: MovieStyle.accent
                        }
                    }
                    MovieText {
                        Layout.fillWidth: true
                        visible: !!text
                        text: entry.modelData.description
                        color: MovieStyle.muted
                        wrapMode: Text.Wrap
                    }
                }
            }
        }
    }
}
