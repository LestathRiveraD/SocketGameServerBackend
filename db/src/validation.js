// Request schemas (zod). Same limits as packages/shared/src/rules.ts and the game server.

import { z } from "zod"
import { HttpError } from "./errors.js"

export const USERNAME_MIN = 3
export const USERNAME_MAX = 16
export const PASSWORD_MIN = 8
export const PASSWORD_MAX = 72 // bcrypt only uses the first 72 bytes
export const CREATURE_TYPES = ["rock", "paper", "scissors"]

export const credentialsSchema = z.object({
    username: z
        .string({ error: "Username is required." })
        .trim()
        .min(USERNAME_MIN, `Username must be ${USERNAME_MIN}-${USERNAME_MAX} characters.`)
        .max(USERNAME_MAX, `Username must be ${USERNAME_MIN}-${USERNAME_MAX} characters.`)
        .regex(/^[a-zA-Z0-9_]+$/, "Username can only use letters, numbers and _."),
    password: z
        .string({ error: "Password is required." })
        .min(PASSWORD_MIN, `Password must be at least ${PASSWORD_MIN} characters.`)
        .max(PASSWORD_MAX, `Password must be at most ${PASSWORD_MAX} characters.`),
})

export const galleryQuerySchema = z.object({
    type: z.enum(CREATURE_TYPES, { error: "type must be rock, paper or scissors." }).optional(),
})

/** Parses `data` or throws a 400 HttpError with the first problem's message. */
export function parse(schema, data) {
    const result = schema.safeParse(data ?? {})
    if (!result.success) throw new HttpError(400, result.error.issues[0]?.message ?? "Invalid request.")
    return result.data
}
