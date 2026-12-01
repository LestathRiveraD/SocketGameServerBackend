import { HttpError } from "../errors.js"
import { verifyToken } from "./jwt.js"

/** Requires `Authorization: Bearer <jwt>`; sets req.user = { userId, username }. */
export function requireAuth(secret) {
    return (req, _res, next) => {
        const header = req.get("authorization") ?? ""
        const [scheme, token] = header.split(" ")
        const user = scheme?.toLowerCase() === "bearer" && token ? verifyToken(token, secret) : null
        if (!user) return next(new HttpError(401, "Please log in again."))
        req.user = user
        next()
    }
}
