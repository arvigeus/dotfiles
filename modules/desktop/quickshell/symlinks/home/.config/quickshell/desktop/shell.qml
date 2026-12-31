//@ pragma UseQApplication
pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Services.SystemTray
import "ui"
import "ui/DesktopContext.js" as DesktopContext
import "spaces/pictures"
import "bar"
import "launcher"
import "drawers"
import "drawers/assistant"
import "drawers/clipboard"
import "drawers/displays"
import "drawers/power"
import "drawers/capture"
import "drawers/events"
import "drawers/notifications"

ShellRoot {
    id: root
    // Register the tray host for the session, including while its drawer is closed.
    readonly property var systemTray: SystemTray

    AssistantInbox {
        openDrawer: (key, output) => root.openAssistantDrawer(key, output)
        publishPresence: true
    }
    SpaceInbox {}

    function openAssistantDrawer(key: string, outputName: string): bool {
        const output = Quickshell.screens.find(screen => screen.name === outputName) ?? drawers.focusedOutput() ?? Quickshell.screens[0];
        if (!output)
            return false;
        drawers.openDrawer(key, output);
        return true;
    }

    InteractionState {
        id: interactions
    }
    Launcher {
        id: launcher
        interactionState: interactions
    }
    Drawers {
        id: drawers
        interactionState: interactions
        onDrawerOpening: key => {
            if (key === "assistant")
                AssistantService.desktopContext = DesktopContext.capture(Hyprland);
            else if (key === "battery" || key === "performance")
                PowerSession.start();
            else if (key === "clipboard")
                ClipboardService.prepare();
        }
    }
    // Run the first status read alongside asynchronous page creation.
    Binding {
        target: AssistantService
        property: "drawerOpen"
        value: drawers.opened && drawers.currentDrawer?.key === "assistant"
    }
    SpaceHost {
        id: spaceHost
        interactionState: interactions
    }
    GlobalShortcut {
        appid: "desktop"
        name: "controller-previous"
        description: qsTr("Previous Space tab or desktop window")
        onPressed: spaceHost.handleBumper(-1)
    }
    GlobalShortcut {
        appid: "desktop"
        name: "controller-next"
        description: qsTr("Next Space tab or desktop window")
        onPressed: spaceHost.handleBumper(1)
    }
    WallpaperRuntime {
        id: wallpaperRuntime
    }
    Variants {
        model: Quickshell.screens
        WallpaperBackground {
            required property ShellScreen modelData
            output: modelData
            external: wallpaperRuntime.externalScreens.includes(modelData?.name)
        }
    }
    NotificationPopups {}
    Binding {
        target: NotificationCenter
        property: "drawerOpen"
        value: drawers.opened && drawers.currentDrawer?.key === "notifications"
    }

    // Session-wide services that must run before any drawer opens.
    Component.onCompleted: {
        // D-Bus activation callers wait until the notification server registers;
        // an error in another service's start must not prevent that.
        NotificationCenter.start();
        Theme.start();
        layoutRefresh.restart();
        DisplayService.start();
        PowerSession.start();
        ClipboardService.start();
        CaptureService.start();
        CalendarService.start();
    }

    GlobalShortcut {
        appid: "desktop"
        name: "dictation"
        description: qsTr("Start or finish local transcription")
        onPressed: DictationService.toggle()
    }
    Connections {
        target: DictationService
        function onMicrophoneSettingsRequested(): void {
            drawers.openDrawer("microphone", drawers.focusedOutput());
        }
        function onHideRequested(): void {
            drawers.dismiss();
            launcher.dismiss();
        }
    }
    Connections {
        target: AssistantService
        function onDesktopDrawerRequested(key: string): void {
            root.openAssistantDrawer(key, "");
        }
    }
    Binding {
        target: DictationService
        property: "pasteBlocked"
        value: !!interactions.activeSurface
    }
    GlobalShortcut {
        appid: "desktop"
        name: "record-region"
        description: qsTr("Record an area or stop the current recording")
        onPressed: CaptureService.recordRegion()
    }

    Connections {
        target: CaptureService
        function onHideRequested(): void {
            drawers.dismiss();
            launcher.dismiss();
        }
    }
    Connections {
        target: interactions
        function onActiveSurfaceChanged(): void {
            if (interactions.activeSurface) {
                CaptureService.guardDismissal();
                DictationService.guardDismissal();
            }
        }
    }

    // WORKAROUND: Hyprland lacks window geometry/order events, so bindings.lua
    // dispatches the custom "desktop-layout-changed" event after layout actions.
    // If the window list order goes stale, check those hooks. External reorder
    // scripts: hyprctl dispatch 'hl.dsp.event("desktop-layout-changed")'
    // Title changes repeat the active address without changing window order.
    property string lastActiveAddress: ""
    Connections {
        target: Hyprland
        function onRawEvent(event: HyprlandEvent): void {
            DisplayService.handleEvent(event.name, event.data);
            if (event.name === "activewindowv2") {
                if (root.lastActiveAddress !== event.data) {
                    root.lastActiveAddress = event.data;
                    layoutRefresh.start();
                }
                return;
            }
            if ((event.name === "custom" && event.data === "desktop-layout-changed") || ["openwindow", "closewindow", "movewindowv2", "changefloatingmode", "fullscreen", "workspacev2", "configreloaded", "monitoraddedv2", "monitorremoved"].includes(event.name))
                layoutRefresh.start();
        }
    }

    Timer {
        id: layoutRefresh
        interval: 180
        onTriggered: Hyprland.refreshToplevels()
    }

    Variants {
        model: Quickshell.screens

        Bar {
            required property ShellScreen modelData
            screen: modelData
            onLauncherRequested: launcher.toggleOn(screen)
            onDrawerRequested: key => drawers.toggleDrawer(key, screen)
        }
    }
}
