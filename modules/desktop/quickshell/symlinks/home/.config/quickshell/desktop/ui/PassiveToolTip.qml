import QtQuick
import QtQuick.Templates as T
import Quickshell

QtObject {
    id: root

    required property Item target
    property string text: target?.text || ""
    property int maximumLineCount: 6
    property bool above: false
    property bool ready: false
    readonly property bool hovered: !target ? false : target.enabled && target instanceof T.AbstractButton ? target.hovered : !!targetHover?.hovered
    // Keyboard focus shows the tip too; pointer and programmatic focus do not.
    // A hidden surface can keep its focus item, unlike its hover.
    readonly property bool focused: target instanceof T.Control && (target as T.Control).visualFocus && !!target.Window.window?.visible
    readonly property bool requested: !!target && (hovered || focused) && !(target instanceof T.AbstractButton && target.down) && target.visible && !!target.Window.window?.visible && text.length > 0

    onRequestedChanged: ready = false
    readonly property bool visible: !!popupLoader.item?.visible
    // Keep the loader out of the target's layout. Only a sustained hover or
    // keyboard focus needs a native window, label and input mask.
    readonly property Loader popupLoader: Loader {
        // HoverHandler continues observing its target when a control is disabled.
        HoverHandler {
            id: targetHover
            parent: root.target
        }

        Timer {
            interval: 800
            running: root.requested
            onTriggered: root.ready = true
        }

        active: root.requested && root.ready
        sourceComponent: PopupWindow {
            id: popup
            // Native Controls tooltips can grab a panel's pointer input on Wayland.
            // This surface is informational: clicks pass through and focus stays put.
            grabFocus: false
            mask: Region {}
            visible: popupLoader.active
            anchor.item: root.target
            anchor.edges: root.above ? Edges.Top : Edges.Bottom
            anchor.gravity: root.above ? Edges.Top : Edges.Bottom
            // Expand the exclusion rectangle so native placement leaves a small gap.
            anchor.margins.top: -Theme.spacingSmall
            anchor.margins.bottom: -Theme.spacingSmall
            // Native window dimensions are integers; never round fractional text down.
            implicitWidth: Math.ceil(Math.min(label.implicitWidth, 480)) + Theme.spacingMedium * 2
            implicitHeight: Math.ceil(label.implicitHeight) + Theme.spacingMedium * 2
            color: "transparent"

            Surface {
                anchors.fill: parent
                radius: Theme.controlRadius
                color: Theme.background
                ShellText {
                    id: label
                    objectName: "tooltipText"
                    anchors.centerIn: parent
                    width: popup.width - Theme.spacingMedium * 2
                    text: root.text
                    wrapMode: Text.Wrap
                    maximumLineCount: root.maximumLineCount
                    elide: Text.ElideRight
                }
            }
        }
    }
}
