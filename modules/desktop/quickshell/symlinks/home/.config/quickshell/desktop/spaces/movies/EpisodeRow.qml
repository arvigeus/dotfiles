import "../../ui"
import QtQuick
import QtQuick.Layouts

MovieButton {
    id: root

    property var episode: ({})
    property var localFile: ({})
    property bool bookmarked: false
    property bool findAvailable: true

    signal optionsRequested
    signal findRequested
    signal subtitlesRequested
    signal deleteRequested(string path)

    objectName: "episodeRow"
    implicitHeight: Math.max(81, episodeText.implicitHeight) + 16
    text: (episode.number || "") + ". " + (episode.title || "")

    contentItem: RowLayout {
        spacing: 16

        CrossfadeImage {
            source: root.episode.image || ""
            imageWidth: 300
            Layout.preferredWidth: 144
            Layout.preferredHeight: 81
            Layout.alignment: Qt.AlignTop
        }

        ColumnLayout {
            id: episodeText

            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 6

            MovieText {
                Layout.fillWidth: true
                text: root.text + (root.bookmarked ? "   ·   Last opened" : "")
                color: root.bookmarked ? MovieStyle.accent : MovieStyle.text
                wrapMode: Text.Wrap
                font.weight: Font.DemiBold
            }

            MovieText {
                Layout.fillWidth: true
                text: root.episode.plot || ""
                wrapMode: Text.Wrap
                color: MovieStyle.muted
            }

            RowLayout {
                id: metadata

                readonly property real score: Number(root.episode.rating)
                readonly property string site: root.episode.ratingSource || ""
                readonly property bool rated: !!site && score > 0 && score <= 10
                visible: !!root.episode.date || rated
                spacing: 6

                MovieText {
                    visible: !!root.episode.date
                    text: root.episode.date || ""
                    color: MovieStyle.muted
                }

                Image {
                    visible: metadata.rated
                    source: visible ? Qt.resolvedUrl("ratings/rating_" + metadata.site.toLowerCase() + ".png") : ""
                    Layout.preferredWidth: 24
                    Layout.preferredHeight: 24
                    fillMode: Image.PreserveAspectFit
                }

                MovieText {
                    objectName: "episodeRating"
                    visible: metadata.rated
                    text: metadata.score.toFixed(1)
                    Accessible.name: metadata.site + ": " + text
                    font.bold: true
                }

                PassiveToolTip {
                    target: metadata
                    text: metadata.rated ? metadata.site : ""
                }
            }
        }

        MovieIconButton {
            visible: root.findAvailable
            iconName: "file-search-corner"
            text: "Find episode " + root.episode.number
            onClicked: root.findRequested()
        }

        MovieIconButton {
            visible: !!root.localFile.path
            iconName: "file-text"
            text: "Subtitles for episode " + root.episode.number
            onClicked: root.subtitlesRequested()
        }

        MovieIconButton {
            iconName: "link"
            text: "Links for episode " + root.episode.number
            onClicked: root.optionsRequested()
        }

        HoldDelete {
            localHint: "Delete local season folder"
            visible: !!root.localFile.path
            torrent: !!root.localFile.torrent
            onActivated: root.deleteRequested(root.localFile.path)
        }
    }
}
