.pragma library
.import "../../ui/Models.js" as Models

// Reconcile by identity, retaining delegates, decoded artwork and scroll position.
function update(model, current, items, append, identity) {
    const keyFor = identity || (item => item && item.id ? String(item.id) : "");
    const seen = new Set(append ? current.map(keyFor) : []);
    const additions = (items || []).filter(item => {
        const key = keyFor(item);
        if (!key || seen.has(key)) return false;
        seen.add(key);
        return true;
    });
    const next = append ? current.concat(additions) : additions;
    if (append) {
        for (const item of additions) model.append({key: keyFor(item), payload: JSON.stringify(item)});
        return next;
    }
    const remaining = Models.retain(model, seen, "key");
    for (let i = 0; i < next.length; ++i) {
        const key = keyFor(next[i]), payload = JSON.stringify(next[i]);
        if (!Models.place(model, remaining, i, key))
            model.insert(i, {key, payload});
        else if (model.get(i).payload !== payload)
            model.setProperty(i, "payload", payload);
    }
    return next;
}
