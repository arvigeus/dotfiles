import QtQuick
import Quickshell

Item {
    id: root

    property string spaceId: "movies"
    property int consumers: 0
    property var resolved: new Map()
    property var pending: new Map()
    property var queued: new Map()
    property int generation: 0

    function acquire() {
        consumers++;
    }

    function release() {
        consumers = Math.max(0, consumers - 1);
        if (!consumers) {
            generation++;
            resolved.clear();
            pending.clear();
            queued.clear();
        }
    }

    function isWarm(key) {
        const saved = resolved.get(key);
        return !!saved && Date.now() - saved.time < 3600000;
    }

    function fetch(url, callback, refresh) {
        const key = String(url);
        if (refresh)
            resolved.delete(key);

        if (isWarm(key)) {
            const saved = resolved.get(key);
            resolved.delete(key);
            resolved.set(key, saved);
            const ticket = {
                callback
            };
            Qt.callLater(() => {
                if (ticket.callback)
                    ticket.callback(saved.file, "");
            });
            return ticket;
        }

        let request = pending.get(key) || queued.get(key);
        if (!request) {
            request = {
                key,
                refresh: !!refresh,
                listeners: new Set()
            };
            queued.set(key, request);
            Qt.callLater(dispatch);
        } else if (refresh) {
            request.refresh = true;
        }

        const ticket = {
            callback,
            cancel() {
                this.callback = null;
                request.listeners.delete(this);
                if (!request.listeners.size && queued.get(key) === request)
                    queued.delete(key);
            }
        };
        request.listeners.add(ticket);
        return ticket;
    }

    // Match the four image_cache.py workers. Keep the backlog here so recycling
    // a card can withdraw its request before any network or disk work starts.
    function dispatch() {
        while (queued.size && pending.size < 4 && worker.item) {
            const request = queued.values().next().value;
            queued.delete(request.key);
            pending.set(request.key, request);
            const epoch = generation;
            worker.item.request("fetch", {
                url: request.key,
                refresh: request.refresh
            }, (file, error) => {
                if (epoch !== generation)
                    return;
                pending.delete(request.key);
                if (queued.size)
                    Qt.callLater(dispatch);
                if (!error) {
                    resolved.delete(request.key);
                    if (resolved.size >= 2000)
                        resolved.delete(resolved.keys().next().value);
                    resolved.set(request.key, {
                        file,
                        time: Date.now()
                    });
                }
                for (const listener of request.listeners)
                    if (listener.callback)
                        listener.callback(file, error);
            });
        }
    }

    visible: false

    Loader {
        id: worker

        active: root.consumers > 0

        sourceComponent: Component {
            Worker {
                backend: "image_cache.py"
                serviceName: "Artwork"
                spaceId: root.spaceId
                startOnDemand: true
            }
        }
    }
}
