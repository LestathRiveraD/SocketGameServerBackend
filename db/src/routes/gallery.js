// GET /api/gallery?type=, GET /api/gallery/stats (spec section 6). Items are GalleryCreature
// (packages/shared/src/types.ts) with a presigned imageUrl.

import { Router } from "express"
import { requireAuth } from "../auth/middleware.js"
import { galleryQuerySchema, parse } from "../validation.js"

export function galleryRoutes({ config, galleryRepository, imageUrls }) {
    const router = Router()
    router.use(requireAuth(config.jwtSecret))

    router.get("/", async (req, res) => {
        const { type } = parse(galleryQuerySchema, req.query)
        const items = await galleryRepository.listByOwner(req.user.userId, { type })
        const creatures = await Promise.all(
            items.map(async ({ imageKey, ...creature }) => ({ ...creature, imageUrl: await imageUrls.sign(imageKey) })),
        )
        res.json({ creatures })
    })

    router.get("/stats", async (req, res) => {
        res.json(await galleryRepository.stats(req.user.userId))
    })

    return router
}
