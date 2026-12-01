// Tokens shared with the game server: HS256, payload { sub: userId, username }, 7 days.

import jwt from "jsonwebtoken"

export const TOKEN_TTL = "7d"

/** @param {{ userId: string, username: string }} user @param {string} secret */
export function signToken(user, secret) {
    return jwt.sign({ sub: user.userId, username: user.username }, secret, {
        algorithm: "HS256",
        expiresIn: TOKEN_TTL,
    })
}

/** @returns {{ userId: string, username: string } | null} */
export function verifyToken(token, secret) {
    try {
        const claims = jwt.verify(token, secret, { algorithms: ["HS256"] })
        if (typeof claims !== "object" || typeof claims.sub !== "string" || typeof claims.username !== "string") {
            return null
        }
        if (typeof claims.exp !== "number") return null // the game server requires exp too
        return { userId: claims.sub, username: claims.username }
    } catch {
        return null
    }
}
