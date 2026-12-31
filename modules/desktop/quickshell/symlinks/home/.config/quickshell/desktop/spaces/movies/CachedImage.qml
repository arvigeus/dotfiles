import QtQuick

Image {
    id: root

    property var cacheService: ImageCache
    property url remoteSource: ""
    property bool deferLoad: false
    property bool deferred: false
    property bool fetching: false
    property bool failed: false
    property bool initialized: false
    property bool retried: false
    property int generation: 0
    property var ticket: null
    readonly property int loadStatus: fetching ? Image.Loading : failed ? Image.Error : status

    function cancelRequest() {
        if (ticket?.cancel)
            ticket.cancel();
        else if (ticket)
            ticket.callback = null;
        ticket = null;
    }

    function resolve(refresh) {
        cancelRequest();
        const url = String(remoteSource);
        const request = ++generation;
        failed = false;
        deferred = false;
        if (!/^https?:\/\//i.test(url)) {
            fetching = false;
            source = remoteSource;
            return;
        }
        fetching = true;
        source = "";
        // Preserve loaded pixels and warm hits during a fast scroll. Only
        // newly encountered cold URLs wait for the view to settle.
        if (deferLoad && !refresh && !cacheService.isWarm?.(url)) {
            deferred = true;
            return;
        }
        ticket = cacheService.fetch(url, (file, error) => {
            if (request !== generation)
                return;

            ticket = null;
            if (error) {
                failed = true;
                fetching = false;
                return;
            }
            source = file;
            fetching = false;
        }, refresh);
    }

    source: ""
    asynchronous: true
    cache: true
    onDeferLoadChanged: {
        if (!deferLoad && deferred)
            resolve(false);
        else if (deferLoad && ticket && !retried) {
            // Layout can move a newly created card into the buffer before
            // the dispatcher runs. Withdraw its cold request in the same turn.
            cancelRequest();
            deferred = true;
        }
    }
    onRemoteSourceChanged: {
        if (initialized) {
            retried = false;
            resolve(false);
        }
    }
    onStatusChanged: {
        if (initialized && !fetching && status === Image.Error && /^https?:\/\//i.test(String(remoteSource)) && !retried) {
            retried = true;
            resolve(true);
        }
    }
    Component.onCompleted: {
        cacheService.acquire();
        initialized = true;
        resolve(false);
    }
    Component.onDestruction: {
        generation++;
        cancelRequest();
        cacheService.release();
    }
}
