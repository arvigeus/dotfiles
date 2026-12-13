pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import "../ui"

// A transparent Top-layer surface with the character at its bottom centre.
// The character and visible controls accept input. The rest passes through.
PanelWindow {
    id: window

    required property var companion
    readonly property alias puppet: puppet
    property bool holding: false
    readonly property real screenWidth: screen?.width ?? width
    readonly property real screenHeight: screen?.height ?? height
    // The character's centre stays at least 80 px inside the screen.
    readonly property real homeRight: clampRight(companion.position.right ?? 110 - width / 2, false)
    readonly property real homeBottom: clampBottom(companion.position.bottom ?? 16)
    readonly property real marginRight: companion.dragging ? companion.dragMargins.x : homeRight
    readonly property real marginBottom: companion.dragging ? companion.dragMargins.y : homeBottom
    readonly property real visibleLeft: Math.max(0, marginRight + width - screenWidth) + 4
    readonly property real visibleRight: width - Math.max(0, -marginRight) - 4
    readonly property real visibleWidth: Math.max(0, visibleRight - visibleLeft)
    readonly property bool interactive: companion.composing || menu.visible || settingsMenu.visible || behaviorMenu.visible || chatModelMenu.visible

    function clampRight(value: real, peeking: bool): real {
        return Math.max(-(width / 2 + (peeking ? 20 : -80)), Math.min(screenWidth - width / 2 - 80, value));
    }
    function clampBottom(value: real): real {
        return Math.max(-10, Math.min(screenHeight - height, value));
    }
    // Cards centre over the character but stay inside the visible screen.
    function cardX(cardWidth: real): real {
        return Math.max(visibleLeft, Math.min(visibleRight - cardWidth, puppet.x + puppet.width / 2 - cardWidth / 2));
    }

    function openLastReply(): void {
        companion.composing = false;
        companion.showDetails = true;
    }

    screen: companion.screen
    anchors {
        bottom: true
        right: true
    }
    margins {
        right: window.marginRight
        bottom: window.marginBottom
    }
    implicitWidth: 460
    implicitHeight: 640
    color: "transparent"
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Top
    WlrLayershell.namespace: "desktop-companion"
    WlrLayershell.keyboardFocus: window.interactive ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
    mask: Region {
        item: window.interactive ? everything : hitArea
        Region {
            item: bubble.interactive ? bubble : null
        }
        Region {
            item: cards.visible ? cards : null
        }
    }

    HyprlandFocusGrab {
        windows: composer.pickingFiles ? [window, composer.attachmentWindow] : [window]
        active: window.interactive
        onCleared: {
            window.companion.composing = false;
            chatModelMenu.close();
            behaviorMenu.close();
            settingsMenu.close();
            menu.close();
        }
    }

    // Direction from the character's eyes to the global cursor, -1..1 with y up.
    readonly property point cursorGaze: {
        const cursor = companion.cursor;
        if (!screen || isNaN(cursor.x))
            return Qt.point(0, 0);
        const left = screen.x + screen.width - marginRight - width;
        const top = screen.y + screen.height - marginBottom - height;
        const dx = cursor.x - (left + puppet.x + puppet.width / 2);
        const dy = cursor.y - (top + puppet.y + 108);
        const distance = Math.hypot(dx, dy);
        if (distance < 1)
            return Qt.point(0, 0);
        const reach = distance / (distance + 220);
        return Qt.point(dx / distance * reach, -dy / distance * reach);
    }

    Item {
        id: everything
        anchors.fill: parent
    }

    Puppet {
        id: puppet
        x: (window.width - width) / 2
        y: window.height - height
        running: window.visible
        asleep: window.companion.asleep
        calm: window.companion.calm
        expression: touch.pressed && !touch.interrupted && window.companion.phase === "idle" ? "curious" : window.companion.expression
        lively: !window.companion.quietDesktop && window.companion.tracking && !window.companion.cursorStill
        wander: window.companion.ambientAllowed && !window.companion.glancing && !window.companion.tracking
        gaze: window.companion.glancing ? window.companion.glance : window.cursorGaze
        level: window.companion.level
        dancing: window.companion.dancing
        foldLeaves: window.companion.focusPhase === "focus" && window.companion.phase === "idle"
        character.hat: window.companion.outfit.hat
        character.glasses: window.companion.outfit.glasses
        character.scarf: window.companion.outfit.scarf
        character.umbrella: window.companion.outfit.umbrella
    }

    Emotes {
        x: puppet.x
        y: puppet.y
        width: puppet.width
        height: puppet.height
        puppet: puppet
    }

    // The body and sprout at rest; squash and hops stay close to it.
    Item {
        id: hitArea
        objectName: "companionHitArea"
        x: puppet.x + 28
        y: puppet.y + 20
        width: 144
        height: 164

        function local(point: point): point {
            return hitArea.mapToItem(puppet, point.x, point.y);
        }

        HoverHandler {
            id: hover
        }
        Timer {
            running: hover.hovered && window.companion.phase === "idle" && !window.companion.handsFree
            interval: 1600
            onTriggered: {
                window.companion.react(Math.random() < 0.3 ? "love" : "content", 2500);
                window.puppet.emote("heart", 1);
                if (Math.random() < 0.3)
                    window.companion.line("petted");
            }
        }
        TapHandler {
            id: touch
            property bool interrupted: false
            acceptedButtons: Qt.LeftButton
            longPressThreshold: 0.35
            onTapped: eventPoint => {
                if (!touch.interrupted) {
                    const point = hitArea.local(eventPoint.position);
                    window.companion.poke(point.x, point.y);
                }
            }
            onLongPressed: window.holding = window.companion.listen("hold")
            onPressedChanged: {
                if (pressed)
                    touch.interrupted = window.companion.interrupt();
                else if (window.holding) {
                    window.holding = false;
                    window.companion.stopListening();
                }
            }
        }
        TapHandler {
            acceptedButtons: Qt.MiddleButton
            onTapped: window.companion.compose()
        }
        TapHandler {
            acceptedButtons: Qt.RightButton
            onTapped: menu.open()
        }
        DragHandler {
            target: null
            onActiveChanged: active ? window.companion.startDrag(centroid.scenePressPosition) : window.companion.endDrag()
        }
        DropArea {
            anchors.fill: parent
            onEntered: {
                window.companion.react("curious", 4000);
                window.companion.line("curious");
            }
            onDropped: drop => {
                const files = drop.urls.map(url => String(url)).filter(url => url.startsWith("file:"));
                if (files.length)
                    window.companion.ask("", {
                        files
                    });
            }
        }
    }

    Rectangle {
        id: bubble
        objectName: "companionBubble"
        readonly property bool showsReply: window.companion.bubbleReply && !window.companion.showDetails && !window.companion.handsFree
        readonly property bool interactive: visible && (showsReply || !!window.companion.approval)
        readonly property real textWidth: Math.max(0, Math.min(window.companion.approval ? 360 : 300, window.visibleWidth - 28))
        readonly property real tail: Math.max(radius, Math.min(width - radius, puppet.x + puppet.width / 2 - x))
        visible: opacity > 0
        opacity: window.companion.bubbleText || showsReply || !!window.companion.approval || (window.companion.status && window.companion.phase === "thinking") ? 1 : 0
        width: window.companion.approval ? Math.min(window.visibleWidth, textWidth + 28) : Math.min(window.visibleWidth, Math.max(label.contentWidth, statusLine.visible ? statusLine.contentWidth : 0, showsReply ? replyLink.implicitWidth : 0) + 28)
        height: content.implicitHeight + 20
        x: window.cardX(width)
        y: puppet.y + 14 - height
        radius: 16
        color: window.companion.approval ? Theme.background : "#fffdf6"
        border.color: window.companion.approval ? Theme.border : "#e2d9c6"
        border.width: 1

        Behavior on opacity {
            NumberAnimation {
                duration: 160
            }
        }
        Rectangle {
            width: 12
            height: 12
            x: bubble.tail - width / 2
            y: bubble.height - height / 2 - 1
            rotation: 45
            color: bubble.color
            border.color: bubble.border.color
            border.width: 1
            z: -1
        }
        Column {
            id: content
            x: 14
            y: 10
            spacing: 4
            Text {
                id: label
                width: bubble.textWidth
                visible: text !== "" && !window.companion.approval
                text: window.companion.bubbleText
                wrapMode: Text.Wrap
                maximumLineCount: 6
                elide: Text.ElideRight
                color: window.companion.bubbleQuote ? "#7a705c" : "#3a3326"
                font.family: Theme.fontFamily
                font.pixelSize: 15
                font.italic: window.companion.bubbleQuote
            }
            Text {
                id: statusLine
                width: bubble.textWidth
                visible: text !== "" && window.companion.phase === "thinking" && !window.companion.approval
                text: window.companion.status
                color: "#8a8170"
                font.family: Theme.fontFamily
                font.pixelSize: 13
            }
            Text {
                id: replyLink
                objectName: "companionViewReply"
                visible: bubble.showsReply
                text: qsTr("View reply")
                color: "#3f8f63"
                font.family: Theme.fontFamily
                font.pixelSize: 14
                font.underline: replyHover.hovered
                HoverHandler {
                    id: replyHover
                    cursorShape: Qt.PointingHandCursor
                }
                TapHandler {
                    onTapped: window.openLastReply()
                }
            }
            ApprovalCard {
                id: approval
                objectName: "companionApproval"
                visible: !!window.companion.approval
                width: bubble.textWidth
                height: implicitHeight
                activity: window.companion.approval ?? ({})
                onDecided: approved => window.companion.decide(approved)
            }
        }
    }

    Column {
        id: cards
        // Children's visibility includes this column's, so test the conditions.
        visible: (window.companion.showDetails && !!window.companion.lastReply) || window.companion.composing
        width: Math.min(380, window.visibleWidth)
        x: window.cardX(width)
        y: (bubble.visible ? bubble.y : puppet.y + 14) - height - 10
        spacing: 8

        DetailsCard {
            id: details
            width: parent.width
            height: implicitHeight
            visible: window.companion.showDetails && !!window.companion.lastReply
            text: window.companion.details || window.companion.lastReply?.text || ""
            canRepeat: !!window.companion.lastReplySpeech && window.companion.phase === "idle"
            canContinue: !!window.companion.lastReply && !window.companion.openingDrawer
            onClosed: window.companion.showDetails = false
            onRepeatRequested: window.companion.say(window.companion.lastReplySpeech)
            onContinueRequested: window.companion.continueInAssistant()
        }
        Composer {
            id: composer
            output: window.screen
            width: parent.width
            visible: window.companion.composing
            hasSelection: window.companion.composerSelection !== ""
            canLook: window.companion.selectedChatModel?.vision !== false
            canShowReply: !!window.companion.lastReply && !window.companion.approval
            canReset: window.companion.phase === "idle" && !!window.companion.history.length
            onSubmitted: (text, files) => window.companion.ask(text, files.length ? {
                    files
                } : undefined)
            onDismissed: window.companion.composing = false
            onConversationRequested: window.companion.listen("auto")
            onReadRequested: text => window.companion.read(text)
            onScreenRequested: window.companion.ask("", {
                screen: true
            })
            onReplyRequested: window.openLastReply()
            onResetRequested: window.companion.newConversation()
            onVisibleChanged: if (visible)
                Qt.callLater(focusInput)
        }
    }

    Text {
        visible: window.companion.asleep
        x: puppet.x + 150
        y: puppet.y + 30
        text: "z z"
        color: "#6f8f80"
        font.family: Theme.fontFamily
        font.pixelSize: 16
        font.italic: true
    }

    Menu {
        id: menu
        objectName: "companionMenu"
        popupType: Popup.Item
        cascade: false
        x: window.cardX(width)
        y: puppet.y + 20 - height
        width: Math.min(290, window.visibleWidth)
        padding: 6
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        delegate: ShellMenuItem {}
        background: Surface {
            color: Theme.background
            radius: Theme.controlRadius
        }

        ShellMenuItem {
            text: qsTr("End conversation")
            visible: window.companion.handsFree
            height: visible ? implicitHeight : 0
            onTriggered: window.companion.endConversation()
        }
        Menu {
            id: behaviorMenu
            title: qsTr("Behavior")
            popupType: Popup.Item
            width: menu.width
            padding: 6
            background: Surface {
                color: Theme.background
                radius: Theme.controlRadius
            }
            Instantiator {
                model: Object.keys(window.companion.behaviors)
                delegate: ShellMenuItem {
                    required property string modelData
                    text: window.companion.behaviors[modelData]?.name ?? modelData
                    Accessible.description: window.companion.behaviors[modelData]?.description ?? ""
                    marked: window.companion.behaviorId === modelData
                    onTriggered: window.companion.setBehavior(modelData)
                }
                onObjectAdded: (index, object) => behaviorMenu.insertItem(index, object)
                onObjectRemoved: (index, object) => behaviorMenu.removeItem(object)
            }
        }
        Menu {
            id: settingsMenu
            title: qsTr("Settings")
            popupType: Popup.Item
            width: menu.width
            padding: 6
            delegate: ShellMenuItem {}
            background: Surface {
                color: Theme.background
                radius: Theme.controlRadius
            }
            Menu {
                id: chatModelMenu
                title: qsTr("Chat model")
                onAboutToShow: window.companion.refreshModels()
                popupType: Popup.Item
                width: menu.width
                padding: 6
                background: Surface {
                    color: Theme.background
                    radius: Theme.controlRadius
                }
                ShellMenuItem {
                    visible: !window.companion.chatModels.length
                    height: visible ? implicitHeight : 0
                    enabled: false
                    text: window.companion.loadingModels ? qsTr("Checking downloaded models…") : window.companion.modelError || qsTr("No downloaded chat models")
                }
                Instantiator {
                    model: window.companion.chatModels
                    delegate: ShellMenuItem {
                        required property var modelData
                        text: modelData.id
                        marked: modelData.id === window.companion.selectedChatModel?.id
                        onTriggered: window.companion.selectModel(modelData.id)
                    }
                    onObjectAdded: (index, object) => chatModelMenu.insertItem(index, object)
                    onObjectRemoved: (index, object) => chatModelMenu.removeItem(object)
                }
            }
            ShellMenuItem {
                text: qsTr("Load models at startup")
                checkable: true
                checked: window.companion.settings.prewarm === true
                onTriggered: window.companion.save({
                    prewarm: checked
                })
            }
            ShellMenuItem {
                text: qsTr("Open memory")
                onTriggered: window.companion.openMemory()
            }
        }
        ShellMenuItem {
            text: qsTr("Goodbye")
            onTriggered: window.companion.goodbye()
        }
    }
}
