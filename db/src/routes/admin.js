// GET  /admin/aws-credentials  -> which AWS keys are in use (masked)
// POST /admin/aws-credentials  -> swap them without a redeploy (see ../awsCredentials.js)
// Only mounted when ADMIN_TOKEN is set; needs "Authorization: Bearer <ADMIN_TOKEN>".

import { createHash, timingSafeEqual } from "node:crypto"
import { Router } from "express"
import { CredentialError, parseCredentials } from "../awsCredentials.js"
import { HttpError } from "../errors.js"

const digest = (s) => createHash("sha256").update(s).digest()

export function adminRoutes({ config, awsRuntime, logger = console }) {
    const router = Router()
    const expected = digest(config.adminToken)

    router.use("/aws-credentials", (req, res, next) => {
        const header = req.get("authorization") ?? ""
        const token = header.toLowerCase().startsWith("bearer ") ? header.slice(7).trim() : ""
        // Hash both sides so timingSafeEqual gets equal lengths and leaks nothing about the token.
        if (!timingSafeEqual(digest(token), expected)) return next(new HttpError(401, "Wrong or missing admin token."))
        if (!awsRuntime) return next(new HttpError(409, "AWS is off on this server."))
        next()
    })

    router.get("/aws-credentials", (_req, res) => res.json(awsRuntime.status()))

    router.post("/aws-credentials", async (req, res) => {
        try {
            const creds = parseCredentials(req.body)
            const result = await awsRuntime.rotate(creds)
            logger.log?.(`AWS keys rotated through /admin: now ${result.accessKeyId}`)
            res.json(result)
        } catch (err) {
            if (!(err instanceof CredentialError)) throw err
            logger.warn?.(`AWS key rotation refused: ${err.message} ${err.hint}`)
            res.status(400).json({ error: err.message, hint: err.hint })
        }
    })

    return router
}
