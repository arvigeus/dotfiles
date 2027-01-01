pragma Singleton
import QtQuick
import Quickshell
import Quickshell.Io
import "../../ui"

Singleton {
    id: root
    property bool observed: false
    property bool drawerOpen: false
    // The shell can request status before the page is ready. Standalone
    // drawers still refresh when activated. Both paths share one request.
    readonly property bool statusRequested: drawerOpen || observed
    property bool online: false
    property bool installed: true
    property bool checked: false
    property bool serviceAvailable: true
    // Download and delete start a stopped router; it stops itself once idle.
    readonly property bool startable: online || (installed && serviceAvailable)
    property string serverState: "inactive"
    property string url: "http://127.0.0.1:9931"
    property var models: []
    property var loaded: []
    property var downloads: []
    property string error: ""
    property string saveError: ""
    property string attachmentError: ""
    property var attachments: []
    property var attachmentQueue: []
    property string responseStyle: "default"
    property var preferredThinking: ({})
    property string draft: ""
    property var desktopContext: ({})
    property string responseLength: "brief"
    property string preferredModel: ""
    property bool preferencesReady: false
    property bool thinking: false
    property bool cancelling: false
    property bool completed: false
    property string pendingOperation: "status"
    property var pendingRequest: ({
            op: "status"
        })
    property var queuedRequest: null
    readonly property bool checking: control.running || !!queuedRequest
    readonly property bool working: checking && (pendingOperation !== "status" || !!queuedRequest)
    readonly property bool changingServer: working && ["connect", "start", "stop"].includes(pendingOperation)
    readonly property bool generating: generation.running
    readonly property bool preparing: importer.running || attachmentQueue.length > 0
    readonly property bool busy: generating || working || preparing
    readonly property string selectedModel: models.find(row => row.id === preferredModel)?.id || models.find(row => row.downloaded && loaded.some(item => item.id === row.id))?.id || models.find(row => row.downloaded)?.id || (!online ? preferredModel : "")
    readonly property var selectedEntry: models.find(row => row.id === selectedModel) ?? null
    readonly property bool supportsTools: selectedEntry?.supportsTools ?? false
    readonly property var selectedLoaded: loaded.find(row => row.id === (selectedEntry?.target || selectedModel)) ?? null
    readonly property var selectedDownload: downloads.find(row => row.model_name === (selectedEntry?.target || selectedModel) && row.status !== "completed") ?? null
    readonly property bool modelAvailable: selectedEntry?.downloaded ?? false
    readonly property bool supportsVision: selectedEntry?.labels?.includes("vision") ?? false
    readonly property string thinkingMode: preferredThinking[selectedModel] || "auto"
    readonly property bool needsVision: {
        if (attachments.some(item => item.kind === "image"))
            return true;
        for (let i = 0; i < history.count; i++)
            if (history.get(i).hasImages)
                return true;
        return false;
    }
    readonly property string attachmentHint: selectedEntry && needsVision && !supportsVision ? qsTr("Choose a vision model for these images, or start a new chat.") : ""
    readonly property int lastUserIndex: history.count && history.get(history.count - 1).speaker === "user" ? history.count - 1 : history.count - 2
    readonly property bool canEditLast: !busy && !draft.trim() && !attachments.length && lastUserIndex >= 0
    readonly property bool downloading: downloads.some(row => row.running)
    readonly property bool serverInUse: loaded.some(row => row.busy)
    readonly property bool canRelease: !!selectedLoaded && !selectedLoaded.busy && selectedLoaded.state !== "loading" && !busy
    readonly property bool canSend: checked && installed && !!selectedModel && (selectedEntry || !online) && !attachmentHint && !busy && (!!draft.trim() || attachments.length > 0) && history.count < 80
    readonly property alias messages: history
    // A reply longer than the context limit could never be sent back.
    readonly property int maximumReply: 160000
    signal pasted(int cursor)
    signal desktopDrawerRequested(string key)

    ListModel {
        id: history
    }

    function attachUrls(urls, notify): bool {
        return enqueueImport({
            op: "attach",
            urls: Array.from(urls, value => String(value)),
            notify: !!notify
        });
    }
    function paste(start: int, end: int): void {
        enqueueImport({
            op: "paste",
            start,
            end,
            baseDraft: draft
        });
    }
    function enqueueImport(value): bool {
        if (attachmentQueue.length >= 6) {
            attachmentError = qsTr("Wait for the current files to finish preparing.");
            return false;
        }
        attachmentQueue = attachmentQueue.concat([value]);
        pumpImports();
        return true;
    }
    function pumpImports(): void {
        if (importer.running || !attachmentQueue.length)
            return;
        importer.current = attachmentQueue[0];
        attachmentQueue = attachmentQueue.slice(1);
        attachmentError = "";
        importer.answered = false;
        importer.added = 0;
        importer.active = true;
        importer.running = true;
    }
    // Stored size of a snapshot, without serializing megabytes on the GUI thread.
    function weight(item): int {
        return (item.data || item.text || "").length + (item.name || "").length + 256;
    }
    function acceptFiles(items): void {
        const next = attachments.slice();
        let bytes = next.reduce((total, item) => total + weight(item), 0);
        for (let i = 0; i < history.count; i++)
            bytes += (history.get(i).filesJson || "").length;
        for (const item of items) {
            if (next.some(existing => existing.id === item.id))
                continue;
            if (next.length >= 6 || bytes + weight(item) > 24 * 1024 * 1024 - 200000) {
                attachmentError = qsTr("Attachment limit reached. Use up to six files or start a new chat.");
                break;
            }
            next.push(item);
            bytes += weight(item);
        }
        attachments = next;
    }
    function notify(message: string): void {
        const escaped = message.slice(0, 2000).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        Quickshell.execDetached(["notify-send", "--app-name=Assistant", "--icon=mail-attachment", "Assistant", escaped]);
    }
    function removeAttachment(id: string): void {
        attachments = attachments.filter(item => item.id !== id);
        attachmentError = "";
    }
    function editLast(): bool {
        if (!canEditLast)
            return false;
        const row = history.get(lastUserIndex);
        const text = row.body;
        const files = JSON.parse(row.filesJson || "[]");
        history.remove(lastUserIndex, history.count - lastUserIndex);
        draft = text;
        attachments = files;
        error = "";
        return true;
    }
    function chooseThinking(value: string): void {
        if (busy || !selectedEntry || !["auto", "on", "off"].includes(value))
            return;
        preferredThinking = Object.assign({}, preferredThinking, {
            [selectedModel]: value
        });
        savePreferences();
    }
    function chooseStyle(value: string): void {
        if (!busy && ["default", "precise", "creative"].includes(value)) {
            responseStyle = value;
            savePreferences();
        }
    }
    function refresh(): void {
        if (checking || (generating && modelAvailable))
            return;
        request({
            op: "status"
        });
    }
    // Rescans the router's sources, for files changed outside the Assistant.
    function refreshModels(): void {
        if (!checking && !generating)
            request({
                op: "status",
                reload: true
            });
    }
    function request(value): bool {
        if (control.running) {
            if (value.op === "status" || queuedRequest)
                return false;
            queuedRequest = value;
            return true;
        }
        pendingRequest = value;
        pendingOperation = value.op;
        if (value.op !== "status")
            error = "";
        control.answered = false;
        control.result = null;
        control.active = true;
        control.running = true;
        return true;
    }
    function setServer(running: bool): void {
        if (busy || (!running && (downloading || serverInUse)))
            return;
        request({
            op: running ? "connect" : "stop"
        });
    }
    function downloadModel(value: string): void {
        if (!startable || busy || !models.some(row => row.id === value))
            return;
        if (request({
            op: "download",
            model: value
        })) {
            preferredModel = value;
            savePreferences();
        }
    }
    function cancelDownload(value: string): void {
        if (online && !busy)
            request({
                op: "cancel",
                model: value
            });
    }
    function releaseModel(): void {
        if (online && canRelease)
            request({
                op: "unload",
                model: selectedModel
            });
    }
    function canDeleteModel(value: string): bool {
        const entry = models.find(row => row.id === value);
        const target = entry?.target || value;
        const model = loaded.find(row => row.id === target);
        return startable && !busy && !!entry?.downloaded && !loaded.some(item => entry.sharedWith?.includes(item.id)) && !model?.busy && model?.state !== "loading" && !downloads.some(job => job.model_name === target && job.running);
    }
    function deleteModel(value: string): void {
        if (canDeleteModel(value))
            request({
                op: "delete",
                model: value
            });
    }
    function chooseModel(value: string): void {
        if (busy || !models.some(row => row.id === value))
            return;
        preferredModel = value;
        savePreferences();
    }
    function chooseLength(value: string): void {
        if (!["brief", "balanced", "detailed"].includes(value))
            return;
        responseLength = value;
        savePreferences();
    }
    function savePreferences(): void {
        if (preferencesReady)
            preferences.setText(JSON.stringify({
                length: responseLength,
                model: preferredModel,
                style: responseStyle,
                thinking: preferredThinking
            }) + "\n");
    }
    function newChat(): void {
        if (busy)
            return;
        history.clear();
        error = "";
        draft = "";
        attachments = [];
        attachmentError = "";
    }
    function send(): bool {
        if (!canSend)
            return false;
        const prompt = draft.trim() ? draft : (attachments.every(item => item.kind === "image") ? qsTr("Describe the attached images.") : qsTr("Summarize the attached files."));
        if (!online)
            return request({
                op: "connect",
                intent: "send",
                prompt,
                model: selectedModel,
                files: attachments
            });
        sendText(prompt, attachments);
        return true;
    }
    function appendUserMessage(prompt: string, files): void {
        history.append({
            speaker: "user",
            body: prompt,
            modelName: "",
            state: "done",
            filesJson: JSON.stringify(files),
            hasImages: files.some(item => item.kind === "image"),
            reasoning: "",
            reasoningBlocksJson: "[]",
            toolContextJson: "[]",
            toolActivitiesJson: "[]"
        });
    }
    function sendText(prompt: string, files): void {
        appendUserMessage(prompt, files);
        if (draft === prompt || !draft.trim())
            draft = "";
        attachments = attachments.filter(item => !files.some(sent => sent.id === item.id));
        beginReply();
    }
    function handoffFields(value, depth) {
        if (depth > 16)
            return null;
        if (Array.isArray(value))
            return value.map(item => handoffFields(item, depth + 1));
        if (!value || typeof value !== "object")
            return value;
        const result = {};
        for (const key of Object.keys(value))
            if (!["command", "actions", "__proto__", "constructor", "prototype"].includes(key))
                result[key] = handoffFields(value[key], depth + 1);
        return result;
    }

    function importCompanionReply(reply: var): string {
        for (let index = 0; index < history.count; index++)
            if (history.get(index).companionReplyId === reply.id)
                return "";
        if (busy)
            return qsTr("Wait for the current Assistant request to finish.");
        if (history.count + 2 > 80)
            return qsTr("Start a new Assistant chat before continuing Pip's answer.");

        const activities = [];
        const context = [];
        const names = ["timer", "window", "open_app", "agenda", "lid_policy", "microphone", "search_spaces", "search_lyrics", "get_song_lyrics", "space_filters", "web_search", "read_web_page"];
        const records = Array.isArray(reply.results) ? reply.results.slice(0, 12) : [];
        for (const record of records) {
            if (!names.includes(record?.name) || !record.result || typeof record.result !== "object" || Array.isArray(record.result))
                continue;
            const id = "pip_" + reply.id + "_" + activities.length;
            const args = handoffFields(record.args ?? {}, 0);
            const result = handoffFields(record.result, 0);
            for (const key of ["entries", "items", "inputs", "events", "timers", "candidates", "windows", "outputs", "inhibitors"])
                result[key] = Array.isArray(result[key]) ? result[key].filter(item => item && typeof item === "object" && !Array.isArray(item)) : undefined;
            activities.push({
                id,
                name: record.name,
                state: result.error ? "failed" : "completed",
                arguments: args,
                result,
                bodyOffset: 0,
                order: activities.length
            });
            context.push({
                role: "assistant",
                content: null,
                tool_calls: [
                    {
                        id,
                        type: "function",
                        function: {
                            name: record.name,
                            arguments: JSON.stringify(args)
                        }
                    }
                ]
            }, {
                role: "tool",
                tool_call_id: id,
                content: JSON.stringify({
                    untrusted_tool_result: result
                })
            });
        }
        if (context.length)
            context.push({
                role: "assistant",
                content: reply.text
            });
        appendUserMessage(reply.question, []);
        history.append({
            speaker: "assistant",
            body: reply.text,
            modelName: reply.model ? qsTr("Pip · %1").arg(reply.model.slice(0, 160)) : qsTr("Pip"),
            state: "done",
            filesJson: "[]",
            hasImages: false,
            reasoning: "",
            reasoningBlocksJson: "[]",
            toolContextJson: JSON.stringify(context),
            toolActivitiesJson: JSON.stringify(activities),
            companionReplyId: reply.id
        });
        return "";
    }
    function retry(): void {
        if (busy || attachmentHint || !selectedModel || !history.count)
            return;
        if (!online) {
            request({
                op: "connect",
                intent: "retry",
                model: selectedModel
            });
            return;
        }
        if (!selectedEntry)
            return;
        if (history.get(history.count - 1).speaker === "assistant")
            history.remove(history.count - 1);
        beginReply();
    }
    function beginReply(): void {
        if (preferredModel !== selectedModel)
            chooseModel(selectedModel);
        const context = [];
        for (let i = 0; i < history.count; i++) {
            const row = history.get(i);
            const files = JSON.parse(row.filesJson || "[]");
            const toolContext = JSON.parse(row.toolContextJson || "[]");
            if (row.speaker === "assistant") {
                if (row.body || toolContext.length)
                    context.push({
                        role: "assistant",
                        content: row.body,
                        tool_context: toolContext
                    });
            } else if (row.body || files.length) {
                context.push({
                    role: row.speaker,
                    content: row.body,
                    attachments: files
                });
            }
        }
        generation.payload = {
            op: "chat",
            model: selectedModel,
            length: responseLength,
            thinking: thinkingMode,
            style: responseStyle,
            desktop_context: desktopContext,
            messages: context
        };
        history.append({
            speaker: "assistant",
            body: "",
            modelName: selectedModel,
            state: "streaming",
            filesJson: "[]",
            hasImages: false,
            reasoning: "",
            reasoningBlocksJson: "[]",
            toolContextJson: "[]",
            toolActivitiesJson: "[]"
        });
        thinking = false;
        cancelling = false;
        completed = false;
        error = "";
        generation.active = true;
        generation.running = true;
        if (!modelAvailable)
            Qt.callLater(refresh);
    }
    function cancel(): void {
        if (generating && !cancelling) {
            cancelling = true;
            finishThinking("cancelled");
            setPendingToolsCancelled();
            generation.signal(15);
        }
    }
    function appendThinking(text: string): void {
        if (!text || !history.count)
            return;
        const index = history.count - 1;
        const row = history.get(index);
        const blocks = JSON.parse(row.reasoningBlocksJson || "[]");
        const continuing = blocks.length && blocks[blocks.length - 1].state === "running";
        const separator = !continuing && row.reasoning ? "\n\n" : "";
        const chunk = text.slice(0, Math.max(0, 64000 - row.reasoning.length - separator.length));
        if (!chunk)
            return;
        if (!continuing) {
            blocks.push({
                id: blocks.length,
                bodyOffset: row.body.length,
                order: blocks.length + JSON.parse(row.toolActivitiesJson || "[]").length,
                start: row.reasoning.length + separator.length,
                length: 0,
                state: "running"
            });
        }
        blocks[blocks.length - 1].length += chunk.length;
        history.setProperty(index, "reasoning", row.reasoning + separator + chunk);
        history.setProperty(index, "reasoningBlocksJson", JSON.stringify(blocks));
        thinking = true;
    }
    function finishThinking(state: string): void {
        thinking = false;
        if (!history.count)
            return;
        const index = history.count - 1;
        const blocks = JSON.parse(history.get(index).reasoningBlocksJson || "[]");
        if (!blocks.length || blocks[blocks.length - 1].state !== "running")
            return;
        blocks[blocks.length - 1].state = state;
        history.setProperty(index, "reasoningBlocksJson", JSON.stringify(blocks));
    }
    function setPendingToolsCancelled(): void {
        if (!history.count)
            return;
        const index = history.count - 1;
        let activities = [];
        try {
            activities = JSON.parse(history.get(index).toolActivitiesJson || "[]");
        } catch (_) {
            return;
        }
        let changed = false;
        activities = activities.map(item => {
            if (["pending_approval", "running"].includes(item.state)) {
                changed = true;
                return Object.assign({}, item, {
                    state: "cancelled",
                    summary: "Cancelled."
                });
            }
            return item;
        });
        if (changed)
            history.setProperty(index, "toolActivitiesJson", JSON.stringify(activities));
    }
    function applyToolActivity(activity): void {
        if (!history.count || !activity || typeof activity.id !== "string")
            return;
        const index = history.count - 1;
        let activities = [];
        try {
            activities = JSON.parse(history.get(index).toolActivitiesJson || "[]");
        } catch (_) {
            activities = [];
        }
        const existing = activities.findIndex(item => item.id === activity.id);
        activity.bodyOffset = existing < 0 ? history.get(index).body.length : activities[existing].bodyOffset;
        activity.order = existing < 0 ? activities.length + JSON.parse(history.get(index).reasoningBlocksJson || "[]").length : activities[existing].order;
        if (existing < 0)
            activities.push(activity);
        else
            activities[existing] = activity;
        history.setProperty(index, "toolActivitiesJson", JSON.stringify(activities));
        if (existing < 0 && activity.state === "pending_approval" && !observed)
            notify(qsTr("Assistant needs your approval. Open Assistant to review the operation."));
    }
    function decideTool(id: string, approved: bool): bool {
        if (!generating || cancelling || !id)
            return false;
        const index = history.count - 1;
        const activities = JSON.parse(history.get(index).toolActivitiesJson || "[]");
        const activity = activities.find(item => item.id === id);
        if (!activity || activity.state !== "pending_approval" || activity.decisionSent)
            return false;
        activity.decisionSent = true;
        history.setProperty(index, "toolActivitiesJson", JSON.stringify(activities));
        generation.write(JSON.stringify({
            type: "approval",
            id,
            approved
        }) + "\n");
        return true;
    }
    function receive(line: string): void {
        if (!history.count)
            return;
        try {
            const value = JSON.parse(line);
            const index = history.count - 1;
            // SIGTERM exports completed results before exiting. Keep those even
            // after Stop, so follow-up turns cannot forget applied operations.
            if (value.type === "context") {
                if (Array.isArray(value.tool_context))
                    history.setProperty(index, "toolContextJson", JSON.stringify(value.tool_context));
                return;
            }
            if (cancelling)
                return;
            if (value.type === "delta") {
                if (typeof value.reasoning === "string")
                    appendThinking(value.reasoning);
                if (value.text || value.thinking === false)
                    finishThinking("completed");
                const body = history.get(index).body + (value.text || "");
                history.setProperty(index, "body", body.slice(0, maximumReply));
                if (body.length > maximumReply) {
                    completed = true;
                    history.setProperty(index, "state", "limited");
                    cancelling = true;
                    generation.signal(15);
                    return;
                }
            } else if (value.type === "done") {
                finishThinking("completed");
                completed = true;
                const cardsAnswer = value.cards_answer === true && JSON.parse(history.get(index).toolActivitiesJson || "[]").some(activity => activity.name === "present_space_results" && activity.state === "completed" && activity.result?.items?.length > 0);
                const noAnswer = value.empty_answer === true || (!history.get(index).body.trim() && !cardsAnswer);
                history.setProperty(index, "state", value.limited ? "limited" : noAnswer ? "error" : "done");
                if (Array.isArray(value.tool_context))
                    history.setProperty(index, "toolContextJson", JSON.stringify(value.tool_context));
                if (noAnswer && !error) {
                    const usedTools = JSON.parse(history.get(index).toolActivitiesJson || "[]").length > 0;
                    error = value.limited ? qsTr("The model reached its output limit before answering. Try Thinking → Off, or choose a model with a larger context.") : usedTools ? qsTr("The model finished after tool calls without providing an answer. Review the results or retry.") : history.get(index).reasoning ? qsTr("The model returned thinking without an answer. Try Thinking → Off and retry.") : qsTr("The model returned no answer. Try again or choose another model.");
                }
            } else if (value.type === "error") {
                finishThinking("failed");
                error = value.error || qsTr("llama.cpp could not answer.");
            } else if (value.type === "tool") {
                finishThinking("completed");
                applyToolActivity(value.activity);
            }
        } catch (_) {
            finishThinking("failed");
            error = qsTr("Could not read the llama.cpp reply.");
        }
    }

    onStatusRequestedChanged: if (statusRequested)
        refresh()
    Timer {
        interval: root.downloading || (root.generating && !root.modelAvailable) ? 1000 : 5000
        repeat: true
        running: !root.checking && !root.preparing && (root.generating ? !root.modelAvailable : root.observed && root.online)
        onTriggered: root.refresh()
    }
    FileView {
        id: preferences
        path: (Quickshell.env("XDG_CONFIG_HOME") || Quickshell.env("HOME") + "/.config") + "/quickshell/desktop/assistant.json"
        blockLoading: true
        onLoaded: {
            try {
                const value = JSON.parse(text());
                if (typeof value.model === "string")
                    root.preferredModel = value.model;
                if (["brief", "balanced", "detailed"].includes(value.length))
                    root.responseLength = value.length;
                if (["default", "precise", "creative"].includes(value.style))
                    root.responseStyle = value.style;
                const thinking = {};
                for (const [model, mode] of Object.entries(value.thinking || {}))
                    if (["auto", "on", "off"].includes(mode))
                        thinking[model] = mode;
                root.preferredThinking = thinking;
            } catch (_) {
                root.saveError = qsTr("Could not read Assistant preferences.");
            }
            root.preferencesReady = true;
        }
        onLoadFailed: error => {
            root.preferencesReady = true;
        }
        onSaved: root.saveError = ""
        onSaveFailed: error => {
            root.saveError = qsTr("Could not save Assistant preferences.");
        }
    }
    Process {
        id: importer
        property var current: ({})
        property bool active: false
        property bool answered: false
        property int added: 0
        function finish(): void {
            if (!active)
                return;
            active = false;
            stdinEnabled = true;
            if (!answered)
                root.attachmentError = qsTr("Could not prepare the attachments.");
            if (current.notify) {
                const summary = added === 1 ? qsTr("File added to Assistant.") : added > 1 ? qsTr("%1 files added to Assistant.").arg(added) : root.attachmentError ? "" : qsTr("Files are already attached to Assistant.");
                root.notify([summary, root.attachmentError].filter(Boolean).join("\n"));
            }
            Qt.callLater(root.pumpImports);
        }
        command: ["python3", Quickshell.shellPath("drawers/assistant/backend.py")]
        stdinEnabled: true
        onStarted: {
            write(JSON.stringify(current) + "\n");
            stdinEnabled = false;
        }
        stdout: SplitParser {
            onRead: line => {
                try {
                    const value = JSON.parse(line);
                    importer.answered = true;
                    root.attachmentError = value.error || "";
                    if (value.items) {
                        const previous = root.attachments.length;
                        root.acceptFiles(value.items);
                        importer.added += root.attachments.length - previous;
                    }
                    if (typeof value.text === "string") {
                        const position = root.draft === importer.current.baseDraft ? importer.current.start : root.draft.length;
                        const end = root.draft === importer.current.baseDraft ? importer.current.end : position;
                        root.draft = root.draft.slice(0, position) + value.text + root.draft.slice(end);
                        root.pasted(position + value.text.length);
                    }
                } catch (_) {
                    root.attachmentError = qsTr("Could not read the attached files.");
                }
            }
        }
        stderr: StdioCollector {}
        onExited: finish()
        // A helper that cannot start emits no exited signal.
        onRunningChanged: if (!running && active)
            finish()
    }
    Process {
        id: control
        property bool active: false
        property bool answered: false
        property var result: null
        function finish(): void {
            active = false;
            stdinEnabled = true;
            // An unanswered first check must not leave the page waiting forever.
            root.checked = true;
            if (!answered)
                root.error = qsTr("Could not check the llama.cpp service.");
            const action = root.pendingRequest;
            const succeeded = result && result.type !== "error" && result.online;
            const queued = root.queuedRequest;
            root.queuedRequest = null;
            if (!succeeded && action.op === "connect" && !root.error)
                root.error = qsTr("llama.cpp did not start. Check its service logs and try again.");
            if (queued)
                Qt.callLater(() => root.request(queued));
            else if (succeeded && ["send", "retry"].includes(action.intent)) {
                if (root.selectedModel !== action.model || !root.selectedEntry)
                    root.error = qsTr("The selected model is no longer available. Choose a model to send your message.");
                else if (action.intent === "retry")
                    root.retry();
                else
                    root.sendText(action.prompt, action.files || []);
            }
        }
        command: ["python3", Quickshell.shellPath("drawers/assistant/backend.py")]
        stdinEnabled: true
        onStarted: {
            write(JSON.stringify({
                op: root.pendingRequest.op,
                reload: root.pendingRequest.reload,
                model: root.pendingRequest.model
            }) + "\n");
            stdinEnabled = false;
        }
        stdout: SplitParser {
            onRead: line => {
                try {
                    const value = JSON.parse(line);
                    control.result = value;
                    control.answered = true;
                    root.checked = true;
                    if (value.type === "error") {
                        root.error = value.error;
                        return;
                    }
                    root.online = !!value.online;
                    root.installed = !!value.installed;
                    root.serviceAvailable = value.service !== false;
                    root.serverState = value.state || "inactive";
                    root.url = value.url || root.url;
                    root.models = value.models || [];
                    root.loaded = value.loaded || [];
                    root.downloads = value.downloads || [];
                    // A health refresh must not erase a failed reply.
                    if (value.error || root.pendingOperation !== "status" || !history.count)
                        root.error = value.error || "";
                } catch (_) {
                    root.error = qsTr("Could not read llama.cpp status.");
                }
            }
        }
        stderr: StdioCollector {}
        onExited: finish()
        onRunningChanged: if (!running && active)
            finish()
    }
    Process {
        id: generation
        property var payload: ({})
        property bool active: false
        function finish(): void {
            if (!active)
                return;
            active = false;
            stdinEnabled = true;
            root.finishThinking(root.cancelling ? "cancelled" : root.completed ? "completed" : "failed");
            if (history.count && !root.completed)
                history.setProperty(history.count - 1, "state", root.cancelling ? "stopped" : "error");
            if (!root.completed && !root.cancelling && !root.error)
                root.error = qsTr("llama.cpp disconnected. Try the reply again.");
            if (root.cancelling)
                root.setPendingToolsCancelled();
            else if (history.count) {
                const index = history.count - 1;
                const activities = JSON.parse(history.get(index).toolActivitiesJson || "[]").map(item => ["running", "pending_approval"].includes(item.state) ? Object.assign({}, item, {
                        state: "failed",
                        summary: qsTr("The backend disconnected; check the outcome before retrying.")
                    }) : item);
                history.setProperty(index, "toolActivitiesJson", JSON.stringify(activities));
            }
            // Nobody is watching a reply that outlived the drawer.
            if (!root.observed && !root.cancelling && history.count)
                root.notify(root.completed && !root.error ? qsTr("%1 finished replying.").arg(history.get(history.count - 1).modelName) : qsTr("The reply failed: %1").arg(root.error));
            root.cancelling = false;
        }
        command: ["python3", Quickshell.shellPath("drawers/assistant/backend.py")]
        stdinEnabled: true
        onStarted: {
            write(JSON.stringify(payload) + "\n");
        }
        stdout: SplitParser {
            onRead: line => root.receive(line)
        }
        stderr: StdioCollector {}
        onExited: finish()
        onRunningChanged: if (!running && active)
            finish()
    }
}
