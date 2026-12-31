import QtQuick
import QtCore
import Quickshell.Io

// Owns the queue, player process and IPC polling for one retained Music Space.
Item {
    id: root
    objectName: "musicPlayback"
    visible: false
    required property var service
    required property var controller
    property bool active: false
    property string playMessage: ""
    property bool preparing: false
    property bool playFailed: false
    property string ipcPath: ""
    property string currentTrackKey: ""
    property var currentTrack: null
    property var playerProcess: null
    property var queueSongs: []
    property var shuffleHistory: []
    property var playHistory: []
    property int currentTrackIndex: -1
    property int playGeneration: 0
    property double position: 0
    property double duration: 0
    property double volume: 70
    property bool playerPollPending: false
    property bool playerPaused: true
    property bool shuffleEnabled: false
    property bool repeatAllEnabled: false
    property bool preferencesLoaded: false
    property string artworkUrl: ""
    property int pendingVideoGeneration: -1
    // The song shuffle will pick, so it can be resolved while this one plays.
    property int plannedNext: -1
    property int preloadGeneration: -1
    property bool streamReused: false
    property int unavailableRun: 0
    // Shown beside the song that replaced an unavailable one.
    property string notice: ""
    signal videoReady

    Settings {
        id: preferences
        location: StandardPaths.writableLocation(StandardPaths.ConfigLocation) + "/quickshell/desktop/music-playback.ini"
        category: "Playback"
    }

    function savePreferences() {
        if (!preferencesLoaded)
            return;
        preferences.setValue("shuffleEnabled", shuffleEnabled);
        preferences.setValue("repeatAllEnabled", repeatAllEnabled);
        preferences.sync();
    }

    onShuffleEnabledChanged: {
        preloadGeneration = -1;
        savePreferences();
        syncMprisState();
    }
    onRepeatAllEnabledChanged: {
        preloadGeneration = -1;
        savePreferences();
        syncMprisState();
    }

    Component.onCompleted: {
        // INI-backed Settings can return strings after reading from disk.
        shuffleEnabled = String(preferences.value("shuffleEnabled", false)) === "true";
        repeatAllEnabled = String(preferences.value("repeatAllEnabled", false)) === "true";
        preferencesLoaded = true;
        syncMprisState();
    }

    Connections {
        target: root.service
        function onWorkerEvent(payload) {
            root.handleMprisEvent(payload);
        }
    }

    readonly property bool longForm: !!currentTrack?.collection && ["concerts", "podcasts", "audiobooks"].includes(currentTrack.source)
    readonly property bool useShuffle: !longForm && shuffleEnabled
    readonly property bool useRepeat: !longForm && repeatAllEnabled
    property double savedPosition: 0
    signal checkpointed(string trackId, string collection, real seconds, bool finished)

    function checkpoint(finished) {
        if (!longForm || !playerProcess || (!finished && (position === savedPosition || position < 0)))
            return;
        savedPosition = position;
        const track = currentTrack;
        const seconds = finished ? 0 : position;
        service.request("checkpoint", {
            track: {source: track.source, collection: track.collection, id: track.id},
            seconds: seconds,
            finished: !!finished
        }, (_, failure) => {
            if (failure)
                notice = failure;
            else
                checkpointed(track.id, track.collection, seconds, !!finished);
        });
    }

    function hasUnplayedNext() {
        return useShuffle ? shuffleHistory.length < queueSongs.length : currentTrackIndex + 1 < queueSongs.length;
    }

    function canGoNext() {
        return !!currentTrack && currentTrackIndex >= 0 && queueSongs.length > 0 && (useRepeat || hasUnplayedNext());
    }

    function canGoPrevious() {
        if (!currentTrack || currentTrackIndex < 0)
            return false;
        if (position > 0)
            return true;
        return useShuffle ? playHistory.length > 0 : currentTrackIndex > 0;
    }

    function syncMprisState() {
        if (!service)
            return;
        service.request("mpris-state", {
            state: {
                track: currentTrack ? {
                    title: currentTrack.title || currentTrack.name || "",
                    artistNames: currentTrack.artistNames || currentTrack.artist || "",
                    album: currentTrack.album || ""
                } : null,
                trackKey: currentTrackKey,
                artUrl: artworkUrl,
                playing: !!playerProcess && !playerPaused,
                paused: playerPaused,
                preparing: preparing,
                active: !!playerProcess,
                position: position,
                duration: duration,
                volume: volume,
                shuffleEnabled: useShuffle,
                repeatAllEnabled: useRepeat,
                canNext: canGoNext(),
                canPrevious: canGoPrevious(),
                canSeek: !!playerProcess
            }
        }, () => {});
    }

    function setArtwork(url) {
        const value = String(url || "");
        if (artworkUrl === value)
            return;
        artworkUrl = value;
        syncMprisState();
    }

    function handleMprisEvent(payload) {
        if (!payload || payload.source !== "mpris")
            return;
        switch (payload.command) {
        case "next":
            if (canGoNext())
                playNext(false);
            break;
        case "previous":
            if (canGoPrevious())
                playPrevious();
            break;
        case "toggle":
            togglePause();
            break;
        case "play":
            if (playerPaused || !playerProcess)
                togglePause();
            break;
        case "pause":
            if (!playerPaused)
                togglePause();
            break;
        case "stop":
            stopPlayback();
            break;
        case "seek-by":
            seekTo(position + Number(payload.value || 0));
            break;
        case "seek-to":
            seekTo(Number(payload.value || 0));
            break;
        case "shuffle":
            if (!longForm)
                shuffleEnabled = !!payload.value;
            break;
        case "repeat":
            if (!longForm)
                repeatAllEnabled = !!payload.value;
            break;
        case "volume":
            changeVolume(Number(payload.value || 0) * 100);
            break;
        case "open-uri":
            controller.playUri(String(payload.value || ""));
            break;
        }
    }

    function recordKey(track) {
        return controller.recordKey(track);
    }

    function seekTo(value) {
        if (!ipcPath || !playerProcess)
            return;
        // Shown at once; the next poll confirms where mpv landed.
        position = Math.max(0, value);
        checkpoint(false);
        service.request("player-command", {
            ipcPath: ipcPath,
            action: "seek",
            value: value
        }, () => {});
        syncMprisState();
    }

    function changeVolume(value) {
        volume = Math.max(0, Math.min(100, Number(value) || 0));
        if (ipcPath && playerProcess)
            service.request("player-command", {
                ipcPath: ipcPath,
                action: "volume",
                value: value
            }, () => {});
        syncMprisState();
    }

    function togglePause() {
        if (!playerProcess) {
            // A failed stream may have expired early; ask for a new one.
            if (currentTrack && currentTrackIndex >= 0)
                playTrackAt(currentTrackIndex, true, playFailed);
            return;
        }
        if (!ipcPath)
            return;
        playerPaused = !playerPaused;
        if (playerPaused)
            checkpoint(false);
        syncMprisState();
        // mpv owns the state; MPRIS may have changed it while polling was off.
        service.request("player-command", {
            ipcPath: ipcPath,
            action: "toggle-pause"
        }, (result, failure) => {
            if (failure) {
                playFailed = true;
                playMessage = failure;
            }
        });
    }

    function playSongs(songs, index) {
        if (!Array.isArray(songs) || index < 0 || index >= songs.length)
            return;
        playHistory = [];
        queueSongs = songs.slice();
        shuffleHistory = [index];
        unavailableRun = 0;
        playTrackAt(index, true);
    }

    // Replace what follows the current song without interrupting it.
    function continueWith(songs) {
        if (!currentTrack || !songs.length)
            return;
        queueSongs = [currentTrack].concat(songs);
        currentTrackIndex = 0;
        shuffleHistory = [0];
        playHistory = [];
        plannedNext = -1;
        preloadGeneration = -1;
        if (playerProcess || preparing)
            syncMprisState();
        else if (playFailed)
            playNext(true);
        else
            playTrackAt(0, true);
    }

    // Catalogue songs take seconds to resolve. Do it while this song plays.
    function preloadNext() {
        if (preloadGeneration === playGeneration || currentTrack?.videoId || !canGoNext())
            return;
        preloadGeneration = playGeneration;
        let index = currentTrackIndex + 1;
        if (useShuffle && queueSongs.length > 1) {
            const others = queueSongs.map((track, index) => index).filter(index => index !== currentTrackIndex);
            const unplayed = others.filter(index => !shuffleHistory.includes(index));
            const candidates = unplayed.length ? unplayed : others;
            index = candidates[Math.floor(Math.random() * candidates.length)];
            plannedNext = index;
        } else if (index >= queueSongs.length)
            index = 0;
        if (index !== currentTrackIndex && queueSongs[index]?.source?.startsWith("catalogue:"))
            service.request("preload", {
                track: queueSongs[index]
            }, () => {});
    }

    function playTrackAt(index, fromHistory, fresh) {
        if (!queueSongs.length || index < 0 || index >= queueSongs.length)
            return;
        const track = queueSongs[index];
        if (!track)
            return;
        if (!fromHistory && currentTrackIndex >= 0 && currentTrackIndex !== index)
            playHistory = playHistory.concat([currentTrackIndex]);
        if (!shuffleHistory.includes(index))
            shuffleHistory = shuffleHistory.concat([index]);
        const generation = ++playGeneration;
        pendingVideoGeneration = track.videoId ? generation : -1;
        checkpoint(false);
        const previousProcess = playerProcess;
        const previousIpcPath = ipcPath;
        playerProcess = null;
        ipcPath = "";
        if (previousProcess)
            previousProcess.destroy();
        if (previousIpcPath)
            service.request("player-cleanup", {
                ipcPath: previousIpcPath
            }, () => {});
        currentTrack = track;
        currentTrackKey = recordKey(track);
        currentTrackIndex = index;
        artworkUrl = "";
        position = 0;
        savedPosition = 0;
        duration = Number(track.duration) || 0;
        playerPaused = false;
        preparing = true;
        playFailed = false;
        plannedNext = -1;
        streamReused = false;
        notice = "";
        playMessage = "Loading " + (track.title || "song") + "…";
        syncMprisState();
        service.request("play", {
            track: track,
            fresh: !!fresh,
            volume: volume
        }, (result, failure) => {
            if (generation !== root.playGeneration) {
                if (result && result.ipcPath)
                    service.request("player-cleanup", {
                        ipcPath: result.ipcPath
                    }, () => {});
                return;
            }
            if (result?.unavailable) {
                skipUnavailable(result.unavailable);
                return;
            }
            if (failure || !result || !Array.isArray(result.command)) {
                preparing = false;
                playFailed = true;
                playerPaused = true;
                playMessage = failure || "Could not resolve this song's stream.";
                syncMprisState();
                return;
            }
            const process = playerComponent.createObject(root, {
                playerCommand: result.command
            });
            if (!process) {
                preparing = false;
                playFailed = true;
                playerPaused = true;
                playMessage = "Could not start the audio player.";
                service.request("player-cleanup", {
                    ipcPath: result.ipcPath || ""
                }, () => {});
                syncMprisState();
                return;
            }
            position = savedPosition = Number(result.start) || 0;
            ipcPath = result.ipcPath || "";
            streamReused = !!result.reused;
            playerProcess = process;
            preparing = false;
            playMessage = "Playing";
            syncMprisState();
        });
    }

    function skipUnavailable(message) {
        // Failed songs never wrap, even with Repeat All enabled. A run of them
        // means no connection, so stop instead of racing through the queue.
        if (++unavailableRun < 3 && hasUnplayedNext()) {
            const skipped = "Skipped " + (currentTrack?.title || "a song") + ". " + message;
            playNext(true);
            notice = skipped;
            return;
        }
        unavailableRun = 0;
        preparing = false;
        playerPaused = true;
        playFailed = true;
        playMessage = message;
        syncMprisState();
    }

    // code is null when the player never started.
    function playerExited(process, code) {
        if (playerProcess !== process)
            return;
        checkpoint(code === 0);
        const completedTrack = currentTrack;
        const socketPath = ipcPath;
        const retry = !!code && streamReused && position < 1;
        playerProcess = null;
        ipcPath = "";
        process.destroy();
        if (socketPath)
            service.request("player-cleanup", {
                ipcPath: socketPath
            }, () => {});
        // A stream resolved ahead of time can be revoked before it is needed.
        if (retry) {
            playTrackAt(currentTrackIndex, true, true);
            return;
        }
        playerPaused = true;
        playFailed = false;
        position = 0;
        if (code === 0 && completedTrack && queueSongs.length > 0) {
            if (completedTrack.videoId ? hasUnplayedNext() : canGoNext()) {
                playNext(true);
                return;
            }
            playMessage = "Queue finished.";
            syncMprisState();
            return;
        }
        playFailed = code !== 0;
        playMessage = code === 0 ? "Playback ended." : code === null ? "Could not start the audio player." : "The stream ended or could not be played.";
        syncMprisState();
    }

    function playNext(fromEnd) {
        if (!queueSongs.length)
            return;
        let nextIndex;
        if (useShuffle && queueSongs.length > 1) {
            let candidates = queueSongs.map((track, index) => index).filter(index => index !== currentTrackIndex);
            candidates = candidates.filter(index => !shuffleHistory.includes(index));
            if (!candidates.length) {
                if (useRepeat) {
                    shuffleHistory = [currentTrackIndex];
                    candidates = queueSongs.map((track, index) => index).filter(index => index !== currentTrackIndex);
                } else if (!fromEnd) {
                    stopPlayback();
                    playMessage = "End of queue.";
                    return;
                } else {
                    playerPaused = true;
                    playMessage = "Queue finished.";
                    return;
                }
            }
            nextIndex = candidates.includes(plannedNext) ? plannedNext : candidates[Math.floor(Math.random() * candidates.length)];
        } else {
            nextIndex = currentTrackIndex + 1;
        }
        if (nextIndex >= queueSongs.length) {
            if (!useRepeat && !fromEnd) {
                stopPlayback();
                playMessage = "End of queue.";
                return;
            }
            if (!useRepeat) {
                playMessage = "Queue finished.";
                return;
            }
            nextIndex = 0;
        }
        playTrackAt(nextIndex);
    }

    function playPrevious() {
        if (!queueSongs.length)
            return;
        if (position > 3) {
            seekTo(0);
            return;
        }
        let previous = Math.max(0, currentTrackIndex - 1);
        if (useShuffle && playHistory.length) {
            previous = playHistory[playHistory.length - 1];
            playHistory = playHistory.slice(0, -1);
        }
        // At the start of the queue, Previous restarts the current song.
        if (previous === currentTrackIndex && playerProcess)
            seekTo(0);
        else
            playTrackAt(previous, true);
    }

    function stopPlayback() {
        checkpoint(false);
        ++playGeneration;
        pendingVideoGeneration = -1;
        const process = playerProcess;
        const socketPath = ipcPath;
        playerProcess = null;
        ipcPath = "";
        if (process)
            process.destroy();
        if (socketPath)
            service.request("player-cleanup", {
                ipcPath: socketPath
            }, () => {});
        playerPaused = true;
        position = 0;
        currentTrack = null;
        currentTrackKey = "";
        currentTrackIndex = -1;
        queueSongs = [];
        shuffleHistory = [];
        playHistory = [];
        preparing = false;
        playFailed = false;
        plannedNext = -1;
        unavailableRun = 0;
        notice = "";
        playMessage = "Playback stopped.";
        artworkUrl = "";
        syncMprisState();
    }

    Component.onDestruction: {
        checkpoint(false);
        const process = playerProcess;
        const socketPath = ipcPath;
        playerProcess = null;
        if (process)
            process.destroy();
        if (socketPath)
            service.request("player-cleanup", {
                ipcPath: socketPath
            }, () => {});
    }

    Timer {
        id: playerTimer
        objectName: "musicStatusTimer"
        interval: 650
        repeat: true
        running: !!root.playerProcess && !!root.ipcPath
        onTriggered: {
            if (root.playerPollPending)
                return;
            root.playerPollPending = true;
            const socketPath = root.ipcPath;
            service.request("player-state", {
                ipcPath: socketPath
            }, (result, failure) => {
                root.playerPollPending = false;
                if (socketPath !== root.ipcPath || failure || !result || !result.ready)
                    return;
                if (root.pendingVideoGeneration === root.playGeneration && result.mediaReady) {
                    root.pendingVideoGeneration = -1;
                    root.videoReady();
                }
                if (root.longForm && result.mediaReady === false)
                    return;
                root.position = Number(result.position) || 0;
                if (root.longForm && (Math.abs(root.position - root.savedPosition) >= 10 || result.paused && !root.playerPaused))
                    root.checkpoint(false);
                root.duration = Number(result.duration) || root.duration;
                root.playerPaused = !!result.paused;
                if (root.position > 0)
                    root.unavailableRun = 0;
                // Skipping quickly through a queue should not resolve every song.
                if (root.position >= 5)
                    root.preloadNext();
                // A poll racing mpv's exit has no volume; keep the listener's level.
                if (typeof result.volume === "number")
                    root.volume = result.volume;
                root.syncMprisState();
            });
        }
    }

    Component {
        id: playerComponent
        Process {
            id: streamPlayer
            property var playerCommand: []
            command: playerCommand
            running: true
            onExited: (code, status) => root.playerExited(streamPlayer, code)
            // A failed start emits no exited; after a real exit this is a no-op.
            onRunningChanged: if (!running)
                root.playerExited(streamPlayer, null)
        }
    }
}
