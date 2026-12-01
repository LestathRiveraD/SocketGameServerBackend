import { createApp } from "../src/app.js"
import { signToken } from "../src/auth/jwt.js"
import { createMemoryGalleryRepository } from "../src/repositories/memoryGalleryRepository.js"
import { createMemoryUserRepository } from "../src/repositories/memoryUserRepository.js"

export const SECRET = "test-secret-".padEnd(64, "x")

export const config = {
    port: 0,
    jwtSecret: SECRET,
    awsRegion: "us-west-2",
    usersTable: "sketchmon-users",
    creaturesTable: "sketchmon-creatures",
    matchesTable: "sketchmon-matches",
    s3Bucket: "sketchmon-drawings-heterogeneas",
    imageUrlExpiresIn: 3600,
}

export const fakeSigner = {
    async sign(key) {
        return key ? `https://signed.example/${key}?X-Amz-Expires=3600` : null
    },
}

/** Starts the app on a random port; returns { url, users, gallery, close, request }. */
export async function startApp({ gallery = createMemoryGalleryRepository(), users = createMemoryUserRepository() } = {}) {
    const quiet = { error() {} }
    const app = createApp({ config, userRepository: users, galleryRepository: gallery, imageUrls: fakeSigner, logger: quiet })
    const server = await new Promise((resolve) => {
        const s = app.listen(0, () => resolve(s))
    })
    const url = `http://127.0.0.1:${server.address().port}`
    async function request(method, path, { body, token, raw } = {}) {
        const headers = {}
        if (body !== undefined) headers["content-type"] = "application/json"
        if (token) headers.authorization = `Bearer ${token}`
        const res = await fetch(url + path, {
            method,
            headers,
            body: raw ?? (body === undefined ? undefined : JSON.stringify(body)),
        })
        const text = await res.text()
        let json = null
        try {
            json = JSON.parse(text)
        } catch {
            /* not JSON */
        }
        return { status: res.status, body: json }
    }
    return { url, users, gallery, request, close: () => new Promise((r) => server.close(r)) }
}

export const tokenFor = (userId, username) => signToken({ userId, username }, SECRET)

export function creatureItem(overrides = {}) {
    const createdAt = overrides.createdAt ?? "2026-12-01T10:00:00.000Z"
    const creatureId = overrides.creatureId ?? "c1"
    return {
        ownerId: "u_owner",
        sk: `${createdAt}#${creatureId}`,
        creatureId,
        name: "Rocky",
        type: "rock",
        maxHp: 40,
        str: 12,
        spd: 7,
        prompt: "a toaster with wings",
        promptAuthor: "test2",
        imageKey: `drawings/m1/${creatureId}.webp`,
        matchId: "m1",
        ownerWon: false,
        createdAt,
        ...overrides,
    }
}
