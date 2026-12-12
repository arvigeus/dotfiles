.pragma library

// Sort once per desktop catalogue update. Each rank retains this order.
function catalogue(entries) {
    return entries.map(entry => {
        const name = entry.name.toLowerCase();
        return {
            entry: entry,
            name: name,
            initials: name.split(/\s+/).map(word => word.charAt(0)).join(""),
            terms: [name, entry.genericName || "", entry.comment || "",
                entry.id, (entry.keywords || []).join(" ")].join(" ").toLowerCase()
        };
    }).sort((a, b) => a.name.localeCompare(b.name) || a.entry.id.localeCompare(b.entry.id));
}

function matches(candidates, text, favoriteIds = []) {
    const query = text.trim().toLowerCase();
    if (!query) {
        const favorites = new Set(favoriteIds);
        const pinned = [], others = [];
        for (const {entry} of candidates)
            (favorites.has(entry.id) ? pinned : others).push(entry);
        return pinned.concat(others);
    }

    const words = query.split(/\s+/);
    const exact = [], prefix = [], substring = [], initials = [], metadata = [];
    for (const item of candidates) {
        const {entry, name} = item;
        if (name === query)
            exact.push(entry);
        else if (name.startsWith(query))
            prefix.push(entry);
        else if (name.includes(query))
            substring.push(entry);
        else if (query.length >= 2 && item.initials === query)
            initials.push(entry);
        else if (words.every(word => item.terms.includes(word)))
            metadata.push(entry);
    }
    return exact.concat(prefix, substring, initials, metadata);
}
