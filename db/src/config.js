// Reads and validates the environment (issue "Shared env and JWT contract").
// Locally the values come from ../.env (shared with the game server) and ./.env; on Render from
// the dashboard. Missing required values stop the server with one clear message.

import { z } from "zod"

const required = (name) => z.string({ error: `${name} is not set` }).trim().min(1, `${name} is not set`)

const schema = z.object({
    PORT: z.coerce.number().int().min(1).max(65535).default(3000),
    JWT_SECRET: required("JWT_SECRET"),
    AWS_REGION: z.string().trim().min(1).default("us-west-2"),
    DDB_USERS_TABLE: required("DDB_USERS_TABLE"),
    DDB_CREATURES_TABLE: required("DDB_CREATURES_TABLE"),
    DDB_MATCHES_TABLE: z.string().trim().min(1).default("sketchmon-matches"),
    S3_BUCKET: z.string().trim().optional(),
    IMAGE_URL_TTL_S: z.coerce.number().int().positive().default(3600),
    // Guards /admin/aws-credentials (swap the AWS keys without a redeploy). Unset = no admin routes.
    ADMIN_TOKEN: z
        .string()
        .trim()
        .optional()
        .refine((v) => !v || v.length >= 32, "ADMIN_TOKEN must be at least 32 characters (it guards the AWS keys)"),
})

export class ConfigError extends Error {
    name = "ConfigError"
}

/** @param {Record<string, string | undefined>} env */
export function loadConfig(env = process.env) {
    const parsed = schema.safeParse(env)
    if (!parsed.success) {
        const problems = parsed.error.issues.map((i) => i.message)
        throw new ConfigError(`Invalid configuration:\n  - ${problems.join("\n  - ")}`)
    }
    const e = parsed.data
    if (e.JWT_SECRET.length < 32) {
        console.warn("warning: JWT_SECRET is shorter than 32 characters; use 64 random characters in production.")
    }
    return {
        port: e.PORT,
        jwtSecret: e.JWT_SECRET,
        awsRegion: e.AWS_REGION,
        usersTable: e.DDB_USERS_TABLE,
        creaturesTable: e.DDB_CREATURES_TABLE,
        matchesTable: e.DDB_MATCHES_TABLE,
        s3Bucket: e.S3_BUCKET || null,
        imageUrlExpiresIn: e.IMAGE_URL_TTL_S,
        adminToken: e.ADMIN_TOKEN || null,
    }
}
