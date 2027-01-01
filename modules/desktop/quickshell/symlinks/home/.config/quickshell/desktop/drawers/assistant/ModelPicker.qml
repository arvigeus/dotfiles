pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../ui"

Popup {
    id: root
    required property Item button
    property bool active: false
    property real maximumWidth: 432
    property int deleteHoldDuration: 1300
    readonly property string query: search.text.trim()
    readonly property var rows: {
        const query = search.text.trim().toLowerCase();
        const downloading = new Set(AssistantService.downloads.filter(job => job.running && job.status !== "completed").map(job => job.model_name));
        const groups = [[], [], []];
        for (const row of AssistantService.models) {
            if ((!AssistantService.needsVision || row.labels.includes("vision")) && [row.id, row.label, row.publisher, row.summary, row.repository, ...row.labels].join(" ").toLowerCase().includes(query))
                groups[row.downloaded ? 0 : downloading.has(row.target || row.id) ? 1 : 2].push(row);
        }
        return groups[0].concat(groups[1], groups[2]);
    }
    parent: button
    popupType: Popup.Item
    y: button.height + 6
    x: Math.max(-button.x, button.width - width)
    width: Math.min(maximumWidth, 432, Math.max(0, (Overlay.overlay?.width ?? 448) - 32))
    height: Math.min(520, Math.max(0, (Overlay.overlay?.height ?? 640) - 32))
    padding: 12
    margins: 8
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
    onActiveChanged: if (!active)
        close()
    onOpened: {
        // Listing never starts llama.cpp; a stopped router shows its last list.
        AssistantService.refresh();
        search.clear();
        search.forceActiveFocus(Qt.PopupFocusReason);
        Qt.callLater(revealSelected);
    }
    Connections {
        target: AssistantService
        function onModelsChanged(): void {
            if (root.visible)
                Qt.callLater(root.revealSelected);
        }
    }
    function revealSelected(): void {
        const selected = root.rows.findIndex(row => row.id === AssistantService.selectedModel);
        if (visible && selected >= 0)
            list.positionViewAtIndex(selected, ListView.Contain);
    }
    onClosed: if (active)
        button.forceActiveFocus()
    function sizeText(size): string {
        return size >= 1 ? qsTr("%1 GB").arg(Number(size).toFixed(1)) : size > 0 ? qsTr("%1 MB").arg(Math.round(size * 1000)) : "";
    }
    function capabilities(entry): var {
        return [entry.labels.includes("vision") ? qsTr("Text and images") : qsTr("Text only"),
                entry.supportsTools ? qsTr("Desktop tools") : qsTr("No desktop tools"),
                entry.labels.includes("reasoning") ? qsTr("Optional thinking") : ""].filter(Boolean);
    }
    function progress(job): real {
        if (!job)
            return -1;
        const total = job.bytes_total || 0;
        const done = job.bytes_downloaded || 0;
        return total > 0 ? Math.max(0, Math.min(1, done / total)) : -1;
    }
    background: Surface {
        color: Theme.background
        radius: Theme.controlRadius
    }
    contentItem: ColumnLayout {
        spacing: Theme.spacingMedium
        RowLayout {
            Layout.fillWidth: true
            InputField {
                id: search
                objectName: "assistantModelSearch"
                Layout.fillWidth: true
                placeholderText: AssistantService.needsVision ? qsTr("Find a vision model") : qsTr("Find a model")
                Accessible.name: placeholderText
            }
            IconButton {
                objectName: "assistantModelsRefresh"
                iconName: "refresh-cw"
                text: qsTr("Refresh models")
                enabled: !AssistantService.checking
                onClicked: AssistantService.refreshModels()
            }
        }
        ScrollListView {
            id: list
            objectName: "assistantModelResults"
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: Theme.spacingMedium
            model: KeyedModel {
                keyField: "id"
                values: root.visible ? root.rows : []
            }
            ScrollBar.vertical: ScrollBar {}
            footer: Column {
                width: list.width
                spacing: Theme.spacingMedium
                ShellText {
                    width: parent.width
                    visible: root.rows.length === 0
                    text: AssistantService.checking ? qsTr("Loading models…") : root.query ? qsTr("No matching local models") : qsTr("No models available")
                    color: Theme.muted
                    wrapMode: Text.Wrap
                }
            }
            delegate: Column {
                id: row
                required property int index
                required property var modelData
                readonly property string targetModel: modelData.target || modelData.id
                readonly property var job: AssistantService.downloads.find(job => job.model_name === targetModel && job.status !== "completed") ?? null
                readonly property bool selected: AssistantService.selectedModel === modelData.id
                readonly property var loadedModel: AssistantService.loaded.find(item => item.id === targetModel) ?? null
                readonly property string instanceState: loadedModel?.busy ? qsTr("Answering") : loadedModel?.state === "loading" ? qsTr("Loading…") : loadedModel?.state === "sleeping" ? qsTr("Sleeping") : loadedModel ? qsTr("Loaded") : ""
                readonly property string activePeer: AssistantService.loaded.find(item => modelData.sharedWith?.includes(item.id))?.id || ""
                readonly property string sharing: activePeer ? qsTr("Unload %1 before deleting these shared files").arg(activePeer) : modelData.sharedWith?.length ? qsTr("Shares files with %1").arg(modelData.sharedWith.join(", ")) : ""
                readonly property string downloadSize: root.sizeText(modelData.downloadGB || 0)
                readonly property string statusText: {
                    if (job?.running)
                        return fraction >= 0 ? qsTr("Downloading · %1%").arg(Math.floor(fraction * 100)) : qsTr("Downloading…");
                    if (job?.error)
                        return qsTr("Download failed");
                    return instanceState || (modelData.downloaded || !downloadSize ? "" : qsTr("~%1").arg(downloadSize));
                }
                readonly property string details: {
                    const entry = modelData;
                    const context = entry.context ? qsTr("%1 token context for the conversation and reply").arg(entry.context.toLocaleString(Qt.locale(), "f", 0)) : "";
                    const storage = downloadSize ? (entry.downloaded ? qsTr("About %1 on disk") : qsTr("About %1 to download")).arg(downloadSize) : root.sizeText(entry.size);
                    const availability = entry.downloaded ? qsTr("Downloaded") : qsTr("Downloads on first message");
                    const state = loadedModel?.state === "sleeping" ? qsTr("Sleeping · reloads on the next message") : instanceState;
                    const warning = loadedModel?.busy || loadedModel?.state === "loading" ? qsTr("In use · deletion unavailable") : "";
                    return [
                        [entry.label, entry.publisher].filter(Boolean).join(" · "),
                        entry.summary,
                        entry.replacement ? qsTr("Replaced by %1. Removing this download hides the old model.").arg(entry.replacement) : "",
                        root.capabilities(entry).join(" · "),
                        context,
                        [availability, storage, state].filter(Boolean).join(" · "),
                        warning, sharing, job?.error,
                        entry.repository
                    ].filter(Boolean).join("\n");
                }
                readonly property real fraction: root.progress(job)
                // A failed download stays listed; downloading again starts over.
                readonly property bool stalled: !!job && !job.running
                width: list.width
                spacing: Theme.spacingMedium
                Button {
                    id: modelButton
                    objectName: "assistantModelRow:" + row.modelData.id
                    width: parent.width
                    implicitHeight: contentItem.implicitHeight + topPadding + bottomPadding
                    padding: Theme.spacingMedium
                    hoverEnabled: true
                    enabled: !AssistantService.busy
                    text: qsTr("Use %1").arg(row.modelData.label)
                    Accessible.name: text
                    Accessible.description: row.details
                    onClicked: {
                        AssistantService.chooseModel(row.modelData.id);
                        root.close();
                    }
                    background: ButtonBackground {
                        idleColor: Theme.surface
                        idleBorderColor: row.selected ? Theme.accent : Theme.border
                        highlighted: modelButton.hovered || modelButton.visualFocus
                        pressed: modelButton.down
                    }
                    PassiveToolTip {
                        objectName: "assistantModelToolTip:" + row.modelData.id
                        target: modelButton
                        maximumLineCount: 20
                        text: action.hovered || action.visualFocus || remove.hovered || remove.visualFocus ? "" : row.details
                    }
                    contentItem: ColumnLayout {
                        spacing: Theme.spacingSmall
                        RowLayout {
                            Layout.fillWidth: true
                            ShellText {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                text: row.modelData.label
                                elide: Text.ElideRight
                                font.weight: row.selected ? Font.DemiBold : Font.Normal
                            }
                            ShellText {
                                objectName: "assistantModelStatus:" + row.modelData.id
                                visible: text !== ""
                                text: row.statusText
                                font.pixelSize: Theme.smallFontSize
                                color: row.job?.error ? Theme.danger : Theme.muted
                                elide: Text.ElideRight
                            }
                            IconButton {
                                id: action
                                objectName: "assistantModelAction:" + row.modelData.id
                                visible: !row.modelData.downloaded
                                iconName: row.job?.running ? "x" : "download"
                                iconColor: row.selected ? Theme.accent : Theme.muted
                                text: row.job?.running ? qsTr("Cancel download") : row.stalled ? qsTr("Retry download") : qsTr("Download model")
                                hint: !row.job?.running && row.downloadSize ? qsTr("Download %1 · about %2").arg(row.modelData.label).arg(row.downloadSize) : text
                                enabled: !AssistantService.busy && (row.job?.running ? AssistantService.online : AssistantService.startable)
                                onClicked: {
                                    if (row.job?.running)
                                        AssistantService.cancelDownload(row.modelData.id);
                                    else
                                        AssistantService.downloadModel(row.modelData.id);
                                }
                            }
                            HoldButton {
                                id: remove
                                objectName: "assistantModelDelete:" + row.modelData.id
                                visible: row.modelData.downloaded
                                text: qsTr("Hold to delete %1 from disk").arg(row.modelData.label)
                                hint: {
                                    if (row.activePeer)
                                        return row.sharing;
                                    const removal = row.sharing ? qsTr("Deleting these files also removes the download for %1.").arg(row.modelData.sharedWith.join(", ")) : qsTr("Removes %1 from disk.").arg(row.modelData.label);
                                    const next = row.modelData.replacement ? qsTr("This entry will disappear. Use %1 instead.").arg(row.modelData.replacement) : qsTr("You can download it again from this list.");
                                    return removal + " " + next;
                                }
                                Accessible.name: text
                                implicitWidth: Theme.controlHeight
                                implicitHeight: Theme.controlHeight
                                horizontalPadding: 8
                                verticalPadding: 8
                                idleColor: "transparent"
                                holdDuration: root.deleteHoldDuration
                                enabled: AssistantService.canDeleteModel(row.modelData.id)
                                armed: root.visible
                                contentItem: Icon {
                                    name: "trash"
                                    color: remove.hovered || remove.visualFocus ? Theme.accent : Theme.muted
                                }
                                onConfirmed: AssistantService.deleteModel(row.modelData.id)
                            }
                        }
                        ProgressBar {
                            id: progressBar
                            Layout.fillWidth: true
                            visible: !!row.job?.running
                            from: 0
                            to: 1
                            value: Math.max(0, row.fraction)
                            indeterminate: row.fraction < 0 && !!row.job?.running
                            implicitHeight: 4
                            background: Rectangle {
                                color: Theme.raised
                                radius: 2
                            }
                            contentItem: Item {
                                Rectangle {
                                    width: progressBar.indeterminate ? parent.width / 3 : progressBar.visualPosition * parent.width
                                    height: 4
                                    radius: 2
                                    color: Theme.accent
                                }
                            }
                        }
                    }
                }
            }
        }
        ShellText {
            objectName: "assistantModelError"
            Layout.fillWidth: true
            visible: !!text
            text: AssistantService.error
            color: Theme.danger
            font.pixelSize: Theme.smallFontSize
            wrapMode: Text.Wrap
        }
    }
}
