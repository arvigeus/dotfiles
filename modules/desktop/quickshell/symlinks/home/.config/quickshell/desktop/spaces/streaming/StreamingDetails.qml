import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import "../movies"

ColumnLayout {
    id: root
    required property var controller
    readonly property var video: controller.selected || ({})
    property string rangeVideoId: video.id || ""
    onRangeVideoIdChanged: {
        rangeToggle.checked = false;
        rangeStart.clear();
        rangeEnd.clear();
        downloads.shown = 12;
        moreFormats.checked = false;
    }
    function seconds(value) {
        if (!value.trim())
            return null;
        const parts = value.trim().split(":");
        if (parts.length > 3 || parts.some(part => !/^\d+$/.test(part)))
            return NaN;
        if (parts.length > 1 && parts.slice(1).some(part => Number(part) >= 60))
            return NaN;
        return parts.reduce((total, part) => total * 60 + Number(part), 0);
    }
    function formatLabel(format) {
        const size = format.size ? (format.size / 1048576).toFixed(1) + " MB" + (!format.audio && !format.hasAudio ? " video" : "") : "";
        return [format.resolution || (format.height ? format.height + "p" : ""), format.fps > 30 ? format.fps + " fps" : "", format.ext.toUpperCase(), format.codec, format.bitrate ? format.bitrate + " kbps" : "", size, "ID " + format.id].filter(Boolean).join(" · ");
    }
    readonly property string accessNotice: {
        if (["private", "needs_auth"].includes(video.availability))
            return "This video requires an eligible signed-in YouTube account.";
        return "";
    }
    spacing: 8
    function resetQuestion() {
        question.clear();
    }
    MovieText {
        Layout.fillWidth: true
        text: root.video.title || ""
        font.bold: true
        font.pixelSize: Math.min(root.controller.gridMode ? 36 : 48, Math.max(26, root.controller.width / 25))
        wrapMode: Text.Wrap
        maximumLineCount: 3
        elide: Text.ElideRight
    }
    MovieText {
        Layout.fillWidth: true
        color: MovieStyle.muted
        wrapMode: Text.Wrap
        text: [root.video.creator, root.video.date, root.video.duration ? Math.floor(root.video.duration / 60) + " min" : "", root.video.views ? Number(root.video.views).toLocaleString() + " views" : ""].filter(Boolean).join("   ·   ")
    }
    Flow {
        Layout.fillWidth: true
        spacing: 8
        MovieButton {
            objectName: "streamingPlay"
            text: "Watch"
            iconName: "play"
            primary: true
            enabled: !root.controller.commandPending && !root.controller.playOpening && !root.accessNotice
            onClicked: root.controller.play(false)
        }
        MovieButton {
            text: "Listen"
            iconName: "headphones"
            enabled: !root.controller.commandPending && !root.accessNotice
            onClicked: root.controller.play(true)
        }
        MovieIconButton {
            objectName: "streamingYouTube"
            visible: !root.accessNotice
            text: "Open on YouTube"
            iconName: "globe"
            onClicked: root.controller.openYouTube()
        }
        MovieButton {
            visible: !!root.accessNotice
            text: "Open on YouTube"
            iconName: "globe"
            onClicked: root.controller.openYouTube()
        }
        MovieButton {
            objectName: "streamingSubscribe"
            visible: !!root.video.channel
            text: root.controller.followedChannel(root.video) ? "Unsubscribe" : "Subscribe"
            iconName: "video"
            highlighted: !!root.controller.followedChannel(root.video)
            enabled: !root.controller.commandPending
            onClicked: root.controller.toggleSubscription(root.video)
        }
    }
    Flickable {
        Layout.fillWidth: true
        Layout.preferredHeight: 42
        clip: true
        contentWidth: detailTabs.implicitWidth
        contentHeight: height
        Row {
            id: detailTabs
            spacing: 4
            Repeater {
                model: [
                    {
                        id: "overview",
                        name: "Overview"
                    },
                    {
                        id: "summary",
                        name: "Summary"
                    },
                    {
                        id: "chapters",
                        name: "Chapters"
                    },
                    {
                        id: "downloads",
                        name: "Downloads"
                    }
                ]
                MovieTab {
                    required property var modelData
                    objectName: "streamingDetailTab:" + modelData.id
                    text: modelData.name
                    highlighted: root.controller.detailTab === modelData.id
                    onClicked: root.controller.detailTab = modelData.id
                }
            }
        }
    }
    MovieText {
        objectName: "streamingDetailError"
        Layout.fillWidth: true
        visible: !!text
        text: root.controller.detailError || root.accessNotice
        wrapMode: Text.Wrap
        color: root.controller.detailError ? MovieStyle.danger : MovieStyle.muted
        maximumLineCount: 3
        elide: Text.ElideRight
    }
    ScrollArea {
        id: content
        Layout.fillWidth: true
        Layout.fillHeight: true
        clip: true
        contentWidth: availableWidth
        ColumnLayout {
            width: content.availableWidth
            spacing: 12
            MovieText {
                visible: root.controller.detailTab === "overview"
                Layout.fillWidth: true
                text: root.video.description || (root.controller.detailLoading ? "" : "No description available.")
                wrapMode: Text.Wrap
            }
            ColumnLayout {
                visible: root.controller.detailTab === "summary"
                Layout.fillWidth: true
                spacing: 10
                MovieButton {
                    objectName: "streamingSummary"
                    text: "Summarize video"
                    enabled: root.controller.gemini && !root.controller.commandPending && !root.accessNotice
                    onClicked: root.controller.startJob("analyze", {
                        videoId: root.video.id
                    })
                }
                MovieText {
                    visible: !root.controller.gemini
                    Layout.fillWidth: true
                    text: "A Gemini API key is needed for video analysis."
                    color: MovieStyle.muted
                    wrapMode: Text.Wrap
                }
                RowLayout {
                    Layout.fillWidth: true
                    MovieInput {
                        id: question
                        objectName: "streamingQuestion"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        maximumLength: 2000
                        placeholderText: "Ask about this video…"
                        enabled: root.controller.gemini && !root.accessNotice
                        onAccepted: if (ask.enabled)
                            ask.clicked()
                    }
                    MovieButton {
                        id: ask
                        text: "Ask Gemini"
                        enabled: root.controller.gemini && !!question.text.trim() && !root.controller.commandPending && !root.accessNotice
                        onClicked: root.controller.startJob("analyze", {
                            videoId: root.video.id,
                            question: question.text
                        })
                    }
                }
                MovieText {
                    visible: !!root.controller.answer
                    Layout.fillWidth: true
                    text: root.controller.answeredQuestion
                    font.bold: true
                    wrapMode: Text.Wrap
                }
                TextEdit {
                    objectName: "streamingAnswer"
                    visible: !!root.controller.answer
                    Layout.fillWidth: true
                    Layout.preferredHeight: contentHeight
                    text: root.controller.answer
                    readOnly: true
                    selectByMouse: true
                    textFormat: TextEdit.MarkdownText
                    wrapMode: TextEdit.Wrap
                    color: MovieStyle.text
                    selectionColor: MovieStyle.accent
                    font.family: MovieStyle.fontFamily
                    font.pixelSize: MovieStyle.fontSize
                }
            }
            ColumnLayout {
                visible: root.controller.detailTab === "chapters"
                Layout.fillWidth: true
                spacing: 6
                MovieText {
                    visible: !root.video.chapters?.length
                    text: "This video has no published chapters."
                    color: MovieStyle.muted
                }
                Repeater {
                    model: root.video.chapters || []
                    MovieButton {
                        required property var modelData
                        Layout.fillWidth: true
                        text: Math.floor(modelData.start / 60) + ":" + String(modelData.start % 60).padStart(2, "0") + "  " + modelData.title
                        enabled: !root.controller.commandPending
                        onClicked: root.controller.play(false, modelData.start)
                    }
                }
            }
            ColumnLayout {
                visible: root.controller.detailTab === "downloads"
                Layout.fillWidth: true
                spacing: 10
                Flow {
                    Layout.fillWidth: true
                    spacing: 8
                    MovieButton {
                        objectName: "streamingBestVideo"
                        text: "Best video"
                        iconName: "film"
                        enabled: downloads.canDownload
                        onClicked: root.controller.startJob("download", {
                            videoId: root.video.id,
                            audio: false,
                            start: downloads.start,
                            end: downloads.end
                        })
                    }
                    MovieButton {
                        objectName: "streamingBestAudio"
                        text: "Best audio"
                        iconName: "music"
                        enabled: downloads.canDownload
                        onClicked: root.controller.startJob("download", {
                            videoId: root.video.id,
                            audio: true,
                            start: downloads.start,
                            end: downloads.end
                        })
                    }
                    MovieButton {
                        id: moreFormats
                        objectName: "streamingMoreFormats"
                        text: checked ? "Hide formats" : "More formats"
                        iconName: "list"
                        checkable: true
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    MovieIconButton {
                        id: rangeToggle
                        objectName: "streamingRangeToggle"
                        text: "Select time range"
                        iconName: "clock"
                        checkable: true
                    }
                    MovieInput {
                        id: rangeStart
                        objectName: "streamingRangeStart"
                        visible: rangeToggle.checked
                        Layout.preferredWidth: 140
                        Layout.minimumWidth: 0
                        placeholderText: "Start (0:00)"
                        maximumLength: 12
                    }
                    MovieInput {
                        id: rangeEnd
                        objectName: "streamingRangeEnd"
                        visible: rangeToggle.checked
                        Layout.preferredWidth: 140
                        Layout.minimumWidth: 0
                        placeholderText: "End (optional)"
                        maximumLength: 12
                    }
                    Item {
                        Layout.fillWidth: true
                    }
                }
                MovieText {
                    visible: rangeToggle.checked
                    Layout.fillWidth: true
                    text: downloads.validRange ? "Times use mm:ss or hh:mm:ss. Video may start a few seconds early." : "Enter a valid time range within the video."
                    color: downloads.validRange ? MovieStyle.muted : MovieStyle.danger
                    wrapMode: Text.Wrap
                }
                ColumnLayout {
                    id: downloads
                    Layout.fillWidth: true
                    property int shown: 12
                    readonly property var start: rangeToggle.checked ? root.seconds(rangeStart.text) : null
                    readonly property var end: rangeToggle.checked ? root.seconds(rangeEnd.text) : null
                    readonly property bool validRange: !rangeToggle.checked || (!isNaN(start) && !isNaN(end) && (start !== null || end !== null) && (end === null || end > (start || 0)) && (!root.video.duration || ((start === null || start < root.video.duration) && (end === null || end <= root.video.duration))))
                    readonly property bool canDownload: !root.controller.detailLoading && !root.controller.commandPending && !root.accessNotice && validRange && !root.video.live && !root.video.upcoming
                    Timer {
                        interval: 30
                        repeat: true
                        running: root.controller.detailTab === "downloads" && moreFormats.checked && downloads.shown < (root.video.formats || []).length
                        onTriggered: downloads.shown += 12
                    }
                    Repeater {
                        model: [false, true]
                        ColumnLayout {
                            required property bool modelData
                            visible: moreFormats.checked
                            Layout.fillWidth: true
                            // yt-dlp lists its best formats last.
                            readonly property var options: (root.video.formats || []).filter(format => format.audio === modelData).reverse()
                            MovieText {
                                text: modelData ? "Audio" : "Video"
                                font.bold: true
                            }
                            MovieText {
                                visible: !options.length
                                text: root.controller.detailLoading ? "Loading formats…" : "No available formats."
                                color: MovieStyle.muted
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 4
                                Repeater {
                                    // Keeps existing buttons while the list grows.
                                    model: ScriptModel {
                                        objectProp: "id"
                                        values: root.controller.detailTab === "downloads" && moreFormats.checked ? options.slice(0, downloads.shown) : []
                                    }
                                    MovieButton {
                                        required property var modelData
                                        objectName: (modelData.audio ? "streamingAudio:" : "streamingVideo:") + modelData.id
                                        width: Math.min(implicitWidth, parent.width)
                                        text: root.formatLabel(modelData)
                                        iconName: modelData.audio ? "music" : "film"
                                        enabled: downloads.canDownload
                                        onClicked: root.controller.startJob("download", {
                                            videoId: root.video.id,
                                            audio: modelData.audio,
                                            formatId: modelData.id,
                                            start: downloads.start,
                                            end: downloads.end
                                        })
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
