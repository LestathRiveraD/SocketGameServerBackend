import assert from "node:assert/strict"
import { after, before, describe, test } from "node:test"
import { createMemoryGalleryRepository } from "../src/repositories/memoryGalleryRepository.js"
import { creatureItem, startApp, tokenFor } from "./helpers.js"

const GALLERY_KEYS = [
    "createdAt", "creatureId", "imageUrl", "matchId", "maxHp", "name", "ownerWon",
    "prompt", "promptAuthor", "spd", "str", "type",
].sort()

describe("gallery routes", () => {
    let api
    const owner = tokenFor("u_owner", "owner")
    const other = tokenFor("u_other", "other")

    before(async () => {
        const gallery = createMemoryGalleryRepository([
            creatureItem({ creatureId: "c1", createdAt: "2026-12-01T10:00:00.000Z", type: "rock", matchId: "m1" }),
            creatureItem({ creatureId: "c2", createdAt: "2026-12-01T11:00:00.000Z", type: "paper", matchId: "m1" }),
            creatureItem({ creatureId: "c3", createdAt: "2026-12-02T09:00:00.000Z", type: "rock", matchId: "m2", ownerWon: true }),
            creatureItem({ creatureId: "x1", ownerId: "u_other", matchId: "m1" }),
        ])
        api = await startApp({ gallery })
    })
    after(() => api.close())

    test("needs a token", async () => {
        assert.equal((await api.request("GET", "/api/gallery")).status, 401)
        assert.equal((await api.request("GET", "/api/gallery/stats")).status, 401)
    })

    test("lists only my creatures, newest first, as GalleryCreature", async () => {
        const res = await api.request("GET", "/api/gallery", { token: owner })
        assert.equal(res.status, 200)
        assert.deepEqual(res.body.creatures.map((c) => c.creatureId), ["c3", "c2", "c1"])
        for (const c of res.body.creatures) assert.deepEqual(Object.keys(c).sort(), GALLERY_KEYS)
        assert.equal(res.body.creatures[0].imageUrl, "https://signed.example/drawings/m1/c3.webp?X-Amz-Expires=3600")
        assert.equal(res.body.creatures[0].ownerWon, true)
    })

    test("filters by type", async () => {
        const res = await api.request("GET", "/api/gallery?type=rock", { token: owner })
        assert.deepEqual(res.body.creatures.map((c) => c.creatureId), ["c3", "c1"])
        const bad = await api.request("GET", "/api/gallery?type=lizard", { token: owner })
        assert.deepEqual(bad, { status: 400, body: { error: "type must be rock, paper or scissors." } })
    })

    test("stats count creatures, distinct matches and matches won", async () => {
        const res = await api.request("GET", "/api/gallery/stats", { token: owner })
        assert.deepEqual(res, { status: 200, body: { matches: 2, wins: 1, creatures: 3 } })
        const empty = await api.request("GET", "/api/gallery/stats", { token: tokenFor("u_new", "new") })
        assert.deepEqual(empty.body, { matches: 0, wins: 0, creatures: 0 })
    })

    test("other players only see their own", async () => {
        const res = await api.request("GET", "/api/gallery", { token: other })
        assert.deepEqual(res.body.creatures.map((c) => c.creatureId), ["x1"])
    })
})
