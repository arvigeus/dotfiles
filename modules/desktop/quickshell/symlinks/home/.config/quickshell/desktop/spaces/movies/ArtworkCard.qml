import "../../ui"
import QtQuick

MovieButton {
    id: root

    // A recycled delegate must never crossfade from a different record.
    property bool pooled: false
    property bool deferArtwork: false

    // A large cacheBuffer keeps delegates ready for reversals. Avoid queuing
    // their cold downloads ahead of the cards that are actually on screen.
    function inViewport() {
        const view = GridView.view || ListView.view;
        return !view || (x + width > view.contentX && x < view.contentX + view.width && y + height > view.contentY && y < view.contentY + view.height);
    }

    ListView.onPooled: pooled = true
    ListView.onReused: reuse()
    GridView.onPooled: pooled = true
    GridView.onReused: reuse()
    readonly property bool showArtwork: visible && !pooled

    // A card passing through the viewport during a burst usually never
    // needs an image. Leave its buffers untouched until the URL can be used.
    property bool waitForArtwork: false
    onImageSourceChanged: if (waitForArtwork && !pooled)
        waitForArtwork = false
    onDeferArtworkChanged: if (!deferArtwork)
        waitForArtwork = false
    function reuse() {
        const key = String(imageSource);
        waitForArtwork = deferArtwork && /^https?:\/\//i.test(key) && !cacheService.isWarm?.(key);
        pooled = false;
    }

    onShowArtworkChanged: if (!showArtwork && !waitForArtwork)
        artwork.item?.clear()

    property var cacheService: ImageCache
    property url imageSource: ""
    property string fallbackIcon: ""
    property string subtitle: ""
    property string badge: ""
    property string leadingBadge: ""
    property string trailingBadge: ""
    property bool favorite: false
    property int imageFillMode: Image.PreserveAspectCrop
    property real imageAspectRatio: 0
    property int imageWidth: 400
    property bool showFallback: true
    property bool titleBold: false
    property int titleHeight: 34
    property int titlePixelSize: fontSize(13)
    property int subtitlePixelSize: fontSize(11)

    function fontSize(value) {
        return Math.round(value * MovieStyle.fontSize / 14);
    }

    padding: 5

    component Badge: Rectangle {
        property string label: ""
        visible: !!label
        width: badgeText.implicitWidth + 16
        height: 24
        radius: MovieStyle.controlRadius
        color: MovieStyle.background

        MovieText {
            id: badgeText
            anchors.centerIn: parent
            text: parent.label
            font.pixelSize: Math.round(11 * MovieStyle.fontSize / 14)
        }
    }

    background: Rectangle {
        visible: root.highlighted || root.hovered || root.activeFocus
        radius: MovieStyle.controlRadius
        color: root.highlighted || root.hovered ? MovieStyle.accentSurface : "transparent"
        border.width: root.highlighted || root.activeFocus ? 2 : 0
        border.color: MovieStyle.accent
    }

    // The image fills the space above fixed-height labels, except for video
    // cards with a fixed aspect ratio. Recycling a title needs no layout pass.
    contentItem: Item {
        id: body

        readonly property int spacing: 8
        readonly property int labelHeight: spacing + titleLabel.height + (root.subtitle ? spacing + subtitleLabel.height : 0)
        implicitWidth: Math.ceil(Math.max(titleLabel.implicitWidth, subtitleLabel.implicitWidth))
        implicitHeight: labelHeight + (root.imageAspectRatio > 0 ? Math.ceil(frame.height) + spacing : 0)

        Rectangle {
            id: frame
            objectName: root.objectName + "ImageFrame"
            width: Math.round(body.width)
            height: root.imageAspectRatio > 0 ? width / root.imageAspectRatio : Math.max(0, Math.round(body.height) - body.labelHeight)
            color: "#80141117"
            radius: MovieStyle.controlRadius
            clip: true

            // A record without a cover only needs the fallback. Once built,
            // keep the buffers with their delegate for subsequent reuse.
            Loader {
                id: artwork

                anchors.fill: parent
                active: root.showArtwork && !root.waitForArtwork && !!root.imageSource.toString()
                onLoaded: active = true

                sourceComponent: CrossfadeImage {
                    cacheService: root.cacheService
                    deferLoad: root.deferArtwork || !root.showArtwork || !root.inViewport()
                    source: root.showArtwork && !root.waitForArtwork ? root.imageSource : ""
                    fillMode: root.imageFillMode
                    imageWidth: root.imageWidth
                }
            }

            Column {
                visible: root.showFallback && !artwork.item?.hasImage
                anchors.centerIn: parent
                width: parent.width - 18
                spacing: 10

                MovieIcon {
                    visible: !!root.fallbackIcon
                    anchors.horizontalCenter: parent.horizontalCenter
                    name: root.fallbackIcon
                    width: 30
                    height: 30
                    opacity: 0.55
                }

                MovieText {
                    width: parent.width
                    text: root.text
                    color: MovieStyle.muted
                    wrapMode: Text.Wrap
                    horizontalAlignment: Text.AlignHCenter
                    maximumLineCount: 4
                }
            }

            Badge {
                label: root.badge
                anchors.left: parent.left
                anchors.bottom: parent.bottom
                anchors.margins: 8
            }

            Badge {
                objectName: root.objectName + "LeadingBadge"
                label: root.leadingBadge
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.margins: 8
            }

            Badge {
                objectName: root.objectName + "TrailingBadge"
                label: root.trailingBadge
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.margins: 8
            }

            Rectangle {
                visible: root.favorite
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 8
                width: 30
                height: 30
                radius: 15
                color: MovieStyle.background

                MovieIcon {
                    anchors.centerIn: parent
                    name: "star-filled"
                    width: 18
                    height: 18
                }
            }
        }

        MovieText {
            id: titleLabel
            y: Math.ceil(frame.height) + body.spacing
            width: frame.width
            height: root.titleHeight
            text: root.text
            font.family: MovieStyle.fontFamily
            font.pixelSize: root.titlePixelSize
            font.bold: root.titleBold
            maximumLineCount: 2
            wrapMode: Text.Wrap
            elide: Text.ElideRight
            verticalAlignment: Text.AlignTop
        }

        MovieText {
            id: subtitleLabel
            visible: !!root.subtitle
            y: titleLabel.y + titleLabel.height + body.spacing
            width: frame.width
            height: 18
            text: root.subtitle
            color: MovieStyle.muted
            font.family: MovieStyle.fontFamily
            font.pixelSize: root.subtitlePixelSize
            elide: Text.ElideRight
        }
    }
}
