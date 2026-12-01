// The REST API (accounts and gallery). Dependencies are injected so tests run without AWS.

import cors from "cors"
import express from "express"
import { explainAwsError } from "./awsErrors.js"
import { HttpError } from "./errors.js"
import { adminRoutes } from "./routes/admin.js"
import { authRoutes } from "./routes/auth.js"
import { galleryRoutes } from "./routes/gallery.js"

export function createApp({ config, userRepository, galleryRepository, imageUrls, awsRuntime = null, logger = console }) {
    const app = express()
    app.disable("x-powered-by")
    // Bearer tokens, no cookies: any origin is safe (Capacitor is https://localhost, Electron file://).
    app.use(cors({ origin: true }))
    app.use(express.json({ limit: "16kb" }))

    app.get("/health", (_req, res) => res.json({ ok: true }))
    app.use("/api", authRoutes({ config, userRepository }))
    app.use("/api/gallery", galleryRoutes({ config, galleryRepository, imageUrls }))
    if (config.adminToken) app.use("/admin", adminRoutes({ config, awsRuntime, logger }))

    app.use((_req, _res, next) => next(new HttpError(404, "Not found.")))

    // Express 5 forwards rejected promises from async handlers here.
    // eslint-disable-next-line no-unused-vars
    app.use((err, _req, res, _next) => {
        if (err instanceof HttpError) return res.status(err.status).json({ error: err.message })
        if (err?.type === "entity.parse.failed") return res.status(400).json({ error: "Invalid JSON." })
        if (err?.type === "entity.too.large") return res.status(413).json({ error: "Request too large." })
        logger.error(err)
        const hint = explainAwsError(err)
        if (hint) logger.error(`hint: ${hint}`)
        res.status(500).json({ error: "Something went wrong. Try again." })
    })

    return app
}
