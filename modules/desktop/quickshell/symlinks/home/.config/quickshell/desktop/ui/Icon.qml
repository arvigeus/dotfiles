import QtQuick
import QtQuick.Window
import QtQuick.Controls.impl as Impl

Item {
    id: root

    property string name: ""
    property color color: Theme.text
    readonly property int status: image.status

    implicitWidth: Theme.iconSize
    implicitHeight: Theme.iconSize

    Impl.IconImage {
        id: image
        anchors.centerIn: parent
        width: Math.min(root.width, root.height)
        height: width
        color: root.color
        source: root.name.length ? Qt.resolvedUrl("../icons/" + root.name + ".svg") : ""
        sourceSize.width: Math.ceil(width * Screen.devicePixelRatio)
        sourceSize.height: Math.ceil(height * Screen.devicePixelRatio)
        fillMode: Image.PreserveAspectFit
    }
}
