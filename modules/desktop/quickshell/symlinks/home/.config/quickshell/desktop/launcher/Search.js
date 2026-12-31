.pragma library

// Allow a plain Latin keyboard to find accented names. Stripping every
// combining mark would also conflate distinct letters such as и and й.
function foldLatin(text) {
    if (!/[^\x00-\x7f]/.test(text))
        return text;
    return text.normalize("NFD").replace(/([a-z])[\u0300-\u036f]+/g, "$1").normalize("NFC");
}

// Sort once per desktop catalogue update. Each rank retains this order.
function catalogue(entries) {
    return entries.map(entry => {
        const name = entry.name.toLowerCase().normalize("NFC");
        const folded = foldLatin(name);
        return {
            entry: entry,
            name: name,
            folded: folded,
            initials: folded.split(/\s+/).map(word => word.charAt(0)).join(""),
            terms: foldLatin([name, entry.genericName || "", entry.comment || "",
                entry.id, (entry.keywords || []).join(" ")].join(" ").toLowerCase())
        };
    }).sort((a, b) => a.name.localeCompare(b.name) || a.entry.id.localeCompare(b.entry.id));
}

function matches(candidates, text, favoriteIds = []) {
    const literal = text.trim().toLowerCase().normalize("NFC");
    if (!literal) {
        const favorites = new Set(favoriteIds);
        const pinned = [], others = [];
        for (const {entry} of candidates)
            (favorites.has(entry.id) ? pinned : others).push(entry);
        return pinned.concat(others);
    }

    const query = foldLatin(literal);
    const words = query.split(/\s+/);
    const exact = [], equivalent = [], prefix = [], substring = [], initials = [], metadata = [];
    for (const item of candidates) {
        const {entry, folded} = item;
        if (item.name === literal)
            exact.push(entry);
        else if (folded === query)
            equivalent.push(entry);
        else if (folded.startsWith(query))
            prefix.push(entry);
        else if (folded.includes(query))
            substring.push(entry);
        else if (query.length >= 2 && item.initials === query)
            initials.push(entry);
        else if (words.every(word => item.terms.includes(word)))
            metadata.push(entry);
    }
    return exact.concat(equivalent, prefix, substring, initials, metadata);
}
