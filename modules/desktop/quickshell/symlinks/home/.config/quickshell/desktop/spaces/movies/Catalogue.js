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
    const remaining = append ? [] : Models.retain(model, seen, "key");
    const retained = new Set(remaining);
    // Insert consecutive new rows together so the view lays them out once.
    let batch = [];
    for (let i = 0; i < additions.length; ++i) {
        const item = additions[i], key = keyFor(item), payload = JSON.stringify(item);
        if (!retained.has(key)) {
            batch.push({key, payload});
            continue;
        }
        if (batch.length) {
            model.insert(i - batch.length, batch);
            batch = [];
        }
        Models.place(model, remaining, i, key);
        if (model.get(i).payload !== payload)
            model.setProperty(i, "payload", payload);
    }
    if (batch.length) model.append(batch);
    return append ? current.concat(additions) : additions;
}
