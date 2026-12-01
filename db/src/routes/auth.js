// POST /api/auth/register, POST /api/auth/login, GET /api/me (spec section 6).

import { Router } from "express"
import { checkPassword, hashPassword } from "../auth/password.js"
import { signToken } from "../auth/jwt.js"
import { requireAuth } from "../auth/middleware.js"
import { HttpError, UsernameTakenError } from "../errors.js"
import { credentialsSchema, parse } from "../validation.js"

const BAD_LOGIN = "Wrong username or password."

export function authRoutes({ config, userRepository }) {
    const router = Router()
    const session = (item) => {
        const user = { userId: item.userId, username: item.displayName ?? item.username }
        return { token: signToken(user, config.jwtSecret), user }
    }

    router.post("/auth/register", async (req, res) => {
        const { username, password } = parse(credentialsSchema, req.body)
        const passwordHash = await hashPassword(password)
        try {
            const item = await userRepository.create({ username, passwordHash })
            res.status(201).json(session(item))
        } catch (err) {
            if (err instanceof UsernameTakenError) throw new HttpError(409, err.message)
            throw err
        }
    })

    router.post("/auth/login", async (req, res) => {
        const body = credentialsSchema.safeParse(req.body ?? {})
        // Same answer for an unknown user, a wrong password or a malformed one.
        if (!body.success) throw new HttpError(401, BAD_LOGIN)
        const item = await userRepository.getByUsername(body.data.username)
        if (!item || !(await checkPassword(body.data.password, item.passwordHash))) {
            throw new HttpError(401, BAD_LOGIN)
        }
        res.json(session(item))
    })

    router.get("/me", requireAuth(config.jwtSecret), (req, res) => {
        res.json({ userId: req.user.userId, username: req.user.username })
    })

    return router
}
