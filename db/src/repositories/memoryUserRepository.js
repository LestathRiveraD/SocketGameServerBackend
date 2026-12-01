// Same interface as dynamoUserRepository, in memory (tests and offline dev).

import { randomUUID } from "node:crypto"
import { UsernameTakenError } from "../errors.js"

export function createMemoryUserRepository() {
    const users = new Map()
    return {
        async getByUsername(username) {
            return users.get(username.toLowerCase()) ?? null
        },
        async create({ username, passwordHash }) {
            const key = username.toLowerCase()
            if (users.has(key)) throw new UsernameTakenError()
            const item = { username: key, userId: `u_${randomUUID()}`, displayName: username, passwordHash, createdAt: new Date().toISOString() }
            users.set(key, item)
            return item
        },
    }
}
