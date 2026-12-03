import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import QtQuick.Window
import Quickshell
import Quickshell.Wayland
import "../ui"

// Enter sends the command. The rows below run individual interactions.
Surface {
    id: root

    required property ShellScreen output
    property string placeholder: qsTr("Type a command…")
    property bool canLook: true
    property bool canShowReply: false
    property bool canReset: false
    property bool hasSelection: false
    property var files: []
    property string attachmentError: ""
    property bool pickingFiles: false
    readonly property alias attachmentWindow: pickerWindow

    signal submitted(string text, var files)
    signal dismissed
    signal conversationRequested
    signal readRequested(string text)
    signal screenRequested
    signal replyRequested
    signal resetRequested

    function focusInput(): void {
        field.forceActiveFocus();
    }

    function attach(urls): void {
        const pending = Array.from(new Set(files.concat(Array.from(urls, String))));
        if (pending.length > 6) {
            attachmentError = qsTr("Attach up to six files.");
            return;
        }
        files = pending;
        attachmentError = "";
    }

    function clearFiles(): void {
        files = [];
        attachmentError = "";
    }

    function send(): void {
        const text = field.text.trim();
        if (!text && !files.length)
            return;
        const attachments = files;
        field.clear();
        clearFiles();
        submitted(text, attachments);
    }

    color: Theme.background
    implicitHeight: layout.implicitHeight + 2 * Theme.spacingSmall
    onVisibleChanged: if (!visible)
        pickingFiles = false

    PanelWindow {
        id: pickerWindow
        screen: root.output
        visible: root.pickingFiles && root.visible
        anchors {
            top: true
            right: true
            bottom: true
            left: true
        }
        color: "#66000000"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "desktop-companion-files"
        WlrLayershell.keyboardFocus: visible ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
        onVisibleChanged: {
            if (visible)
                Qt.callLater(() => {
                    if (pickerWindow.visible)
                        filePicker.open();
                });
            else
                filePicker.close();
        }

        Item {
            id: pickerHost
            anchors.fill: parent
        }
        FileDialog {
            id: filePicker
            objectName: "companionFilePicker"
            title: qsTr("Attach files")
            acceptLabel: qsTr("Attach")
            parentWindow: pickerHost.Window.window
            options: FileDialog.DontUseNativeDialog
            popupType: Popup.Item
            fileMode: FileDialog.OpenFiles
            onAccepted: if (root.visible)
                root.attach(selectedFiles)
            onVisibleChanged: if (!visible) {
                root.pickingFiles = false;
                if (root.visible)
                    Qt.callLater(root.focusInput);
            }
        }
    }

    ColumnLayout {
        id: layout
        anchors.fill: parent
        anchors.margins: Theme.spacingSmall
        spacing: Theme.spacingSmall
        Keys.onEscapePressed: root.dismissed()
        RowLayout {
            spacing: Theme.spacingSmall
            PlainInputField {
                id: field
                objectName: "companionInput"
                Layout.fillWidth: true
                placeholderText: root.placeholder
                onAccepted: root.send()
            }
            ShellButton {
                text: qsTr("Send")
                enabled: field.text.trim() !== "" || root.files.length > 0
                onClicked: root.send()
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: root.files.length > 0
            ShellText {
                objectName: "companionAttachedFiles"
                Layout.fillWidth: true
                text: root.files.map(url => decodeURIComponent(url.split("/").pop())).join(", ")
                elide: Text.ElideRight
            }
            ShellButton {
                objectName: "companionClearFiles"
                text: qsTr("Clear files")
                onClicked: root.clearFiles()
            }
        }
        ShellText {
            Layout.fillWidth: true
            visible: text !== ""
            text: root.attachmentError
            wrapMode: Text.Wrap
        }
        GridLayout {
            Layout.fillWidth: true
            columns: root.width >= 280 ? 2 : 1
            uniformCellWidths: true
            columnSpacing: Theme.spacingSmall
            rowSpacing: Theme.spacingSmall

            ShellButton {
                objectName: "companionStartConversation"
                Layout.fillWidth: true
                idleColor: "transparent"
                text: qsTr("Start conversation")
                onClicked: root.conversationRequested()
            }
            ShellButton {
                objectName: "companionReadText"
                Layout.fillWidth: true
                idleColor: "transparent"
                text: field.text.trim() || !root.hasSelection ? qsTr("Read aloud") : qsTr("Read selection")
                enabled: field.text.trim() !== "" || root.hasSelection
                onClicked: {
                    root.readRequested(field.text);
                    field.clear();
                }
            }
            ShellButton {
                Layout.fillWidth: true
                idleColor: "transparent"
                text: qsTr("Look at screen")
                visible: root.canLook
                onClicked: root.screenRequested()
            }
            ShellButton {
                objectName: "companionAttachFiles"
                Layout.fillWidth: true
                idleColor: "transparent"
                text: qsTr("Attach files")
                onClicked: root.pickingFiles = true
            }
            ShellButton {
                objectName: "companionLastReply"
                Layout.fillWidth: true
                idleColor: "transparent"
                text: qsTr("Last reply")
                visible: root.canShowReply
                onClicked: root.replyRequested()
            }
            ShellButton {
                Layout.fillWidth: true
                idleColor: "transparent"
                text: qsTr("New chat")
                visible: root.canReset
                onClicked: root.resetRequested()
            }
        }
    }
}
