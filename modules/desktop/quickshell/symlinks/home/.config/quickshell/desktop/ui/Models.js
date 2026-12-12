.pragma library

// Apply keyed snapshots to a ListModel without recreating delegates (keeping
// form state and focus). Used instead of ScriptModel { objectProp } for lists
// whose rows can reorder: Quickshell 0.3.2 moves such rows but leaves their
// delegates' modelData at the pre-move record.
// Qt 6.12 can signal changes for identical JS objects in dynamic roles.
// Compare plain snapshots by value, independent of dictionary key order.
function equal(a, b) {
    if (a === b) return true;
    if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
    if (Array.isArray(a)) {
        if (!Array.isArray(b) || a.length !== b.length) return false;
        for (let i = 0; i < a.length; ++i)
            if (!equal(a[i], b[i])) return false;
        return true;
    }
    if (Object.getPrototypeOf(a) !== Object.prototype || Object.getPrototypeOf(b) !== Object.prototype) return false;
    let count = 0;
    for (const key in a) {
        if (!(key in b) || !equal(a[key], b[key])) return false;
        ++count;
    }
    for (const key in b) --count;
    return count === 0;
}

function sync(model, values, identity, role = "record") {
    const wanted = new Set(values.map(entry => entry[identity]));
    const remaining = retain(model, wanted, "identity");
    values.forEach((entry, index) => {
        const key = entry[identity];
        if (!place(model, remaining, index, key))
            model.insert(index, {identity: key, [role]: entry});
        else if (!equal(model.get(index)[role], entry))
            model.setProperty(index, role, entry);
    });
    // Rows left over from duplicate keys.
    if (model.count > values.length) model.remove(values.length, model.count - values.length);
}

// Remove obsolete rows in contiguous runs. Keep the surviving keys in reverse
// order so the next untouched row is always at the end of the array.
function retain(model, wanted, keyRole) {
    const remaining = [];
    let end = model.count;
    for (let i = end - 1; i >= 0; --i) {
        const key = model.get(i)[keyRole];
        if (!wanted.has(key)) continue;
        if (end > i + 1) model.remove(i + 1, end - i - 1);
        remaining.push(key);
        end = i;
    }
    if (end) model.remove(0, end);
    return remaining;
}

// Rows before index are final. Search the JS keys instead of repeatedly
// calling ListModel.get() across the QML boundary. The caller inserts misses.
function place(model, remaining, index, key) {
    if (!remaining.length) return false;
    if (remaining[remaining.length - 1] === key) {
        remaining.pop();
        return true;
    }
    const position = remaining.lastIndexOf(key);
    if (position < 0) return false;
    model.move(index + remaining.length - 1 - position, index, 1);
    remaining.splice(position, 1);
    return true;
}
