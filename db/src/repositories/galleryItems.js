// Shared by both gallery repositories: creature item -> GalleryCreature (without imageUrl, which
// the route signs) and the stats rule.

export function toGalleryCreature(item) {
    return {
        creatureId: item.creatureId,
        name: item.name,
        type: item.type,
        maxHp: Number(item.maxHp),
        str: Number(item.str),
        spd: Number(item.spd),
        prompt: item.prompt ?? "",
        promptAuthor: item.promptAuthor ?? "",
        matchId: item.matchId,
        ownerWon: Boolean(item.ownerWon),
        createdAt: item.createdAt,
        imageKey: item.imageKey ?? null,
    }
}

/** { matches, wins, creatures }: creature count, distinct matches, distinct matches won. */
export function statsFrom(items) {
    const matches = new Set()
    const wins = new Set()
    for (const item of items) {
        matches.add(item.matchId)
        if (item.ownerWon) wins.add(item.matchId)
    }
    return { matches: matches.size, wins: wins.size, creatures: items.length }
}
