// Swap the AWS keys of the running REST API, without a redeploy (POST /admin/aws-credentials).
//
// AWS Academy Learner Lab keys expire with each lab session (~4 h). Changing them in the Render
// env group redeploys every linked service, so scripts/rotate-aws-keys.js sends the fresh keys to
// the running services instead. Here:
//   1. parseCredentials checks the request body;
//   2. rotate() builds new clients with those keys and proves they work (a GetItem on the users
//      table, the same call login makes); if that fails nothing changes;
//   3. the new clients replace the old ones. Repositories hold `runtime.doc`, which always forwards
//      to the current client, and the image signer asks `runtime.s3()` each time.
//
// The keys live in memory only: a restart (deploy, or the free tier waking up) goes back to the
// keys in the environment. status() reports `source` so the script can notice and resend them.
// No AWS SDK import here, so the tests run without it (the SDK side is in awsClients.js).

import { createHash } from "node:crypto"
import { explainAwsError } from "./awsErrors.js"

const KEY_ID = /^[A-Z0-9]{16,128}$/
const MAX_SECRET = 128
const MAX_SESSION_TOKEN = 4096

export class CredentialError extends Error {
    name = "CredentialError"
    /** @param {string} message @param {string} [hint] */
    constructor(message, hint = "") {
        super(message)
        this.hint = hint
    }
}

export const maskKey = (id) => (id ? `${id.slice(0, 4)}…${id.slice(-4)}` : "")

/** Lets the rotation script compare keys without either side printing them. */
export const keyFingerprint = (id) => (id ? createHash("sha256").update(id).digest("hex").slice(0, 12) : "")

/** Body: { accessKeyId, secretAccessKey, sessionToken? }. Throws CredentialError. */
export function parseCredentials(body) {
    if (!body || typeof body !== "object" || Array.isArray(body)) throw new CredentialError("Body must be a JSON object.")
    let { accessKeyId, secretAccessKey, sessionToken = "" } = body
    sessionToken ??= ""
    if (![accessKeyId, secretAccessKey, sessionToken].every((v) => typeof v === "string")) {
        throw new CredentialError("accessKeyId and secretAccessKey are required strings; sessionToken is a string.")
    }
    accessKeyId = accessKeyId.trim()
    secretAccessKey = secretAccessKey.trim()
    sessionToken = sessionToken.trim()
    if (!KEY_ID.test(accessKeyId)) throw new CredentialError("accessKeyId doesn't look like an AWS access key id.")
    if (!secretAccessKey || secretAccessKey.length > MAX_SECRET || /\s/.test(secretAccessKey)) {
        throw new CredentialError("secretAccessKey is empty, too long or contains spaces.")
    }
    if (sessionToken.length > MAX_SESSION_TOKEN) throw new CredentialError("sessionToken is too long.")
    if (accessKeyId.startsWith("ASIA") && !sessionToken) {
        throw new CredentialError(
            "Temporary keys (ASIA...) need their sessionToken.",
            "Copy all three lines from Learner Lab: AWS Details -> AWS CLI: Show.",
        )
    }
    return { accessKeyId, secretAccessKey, sessionToken }
}

/**
 * @param {{
 *   config: { awsRegion: string },
 *   buildClients: (creds: object | null) => { doc: { send: Function }, s3: object },
 *   verify: (clients: object) => Promise<void>,
 *   initialKeyId?: string,
 *   now?: () => number,
 * }} deps  buildClients(null) = the keys from the environment
 */
export function createAwsRuntime({ config, buildClients, verify, initialKeyId = "", now = Date.now }) {
    let clients = buildClients(null)
    let keyId = initialKeyId
    let source = "env"
    let updatedAt = null
    let pending = Promise.resolve()

    async function rotateNow(creds) {
        const next = buildClients(creds)
        try {
            await verify(next)
        } catch (err) {
            throw new CredentialError(`AWS rejected these keys (${err?.name ?? "Error"}).`, explainAwsError(err) ?? "")
        }
        clients = next
        keyId = creds.accessKeyId
        source = "admin"
        updatedAt = now()
        return status()
    }

    function status() {
        return {
            service: "api",
            source,
            accessKeyId: maskKey(keyId),
            fingerprint: keyFingerprint(keyId),
            updatedAt,
            region: config.awsRegion,
        }
    }

    return {
        /** Repositories hold this; it always uses the current DynamoDB document client. */
        doc: { send: (command, ...rest) => clients.doc.send(command, ...rest) },
        /** The image signer calls this for every URL. */
        s3: () => clients.s3,
        status,
        /** Two rotations at once run one after the other. */
        rotate(creds) {
            const run = pending.then(() => rotateNow(creds))
            pending = run.catch(() => undefined)
            return run
        },
    }
}
