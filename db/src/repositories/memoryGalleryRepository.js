// Same interface as dynamoGalleryRepository, in memory (tests). `add(item)` takes a raw
// creatures-table item, as the game server writes it.

import { statsFrom, toGalleryCreature } from "./galleryItems.js"

export function createMemoryGalleryRepository(initial = []) {
    const items = [...initial]
    const mine = (userId) =>
        items.filter((i) => i.ownerId === userId).sort((a, b) => (a.sk < b.sk ? 1 : a.sk > b.sk ? -1 : 0))
    return {
        add(item) {
            items.push(item)
        },
        async listByOwner(userId, { type } = {}) {
            return mine(userId)
                .filter((i) => !type || i.type === type)
                .map(toGalleryCreature)
        },
        async stats(userId) {
            return statsFrom(mine(userId))
        },
    }
}
