import assert from "node:assert/strict"
import { after, before, describe, test } from "node:test"
import { createApp } from "../src/app.js"
import { createAwsRuntime, keyFingerprint } from "../src/awsCredentials.js"
import { createMemoryGalleryRepository } from "../src/repositories/memoryGalleryRepository.js"
import { createMemoryUserRepository } from "../src/repositories/memoryUserRepository.js"
import { config as baseConfig, fakeSigner } from "./helpers.js"

const ADMIN = "a".repeat(48)
const NEW = { accessKeyId: "ASIANEWKEY0000001234", secretAccessKey: "s".repeat(40), sessionToken: "t".repeat(900) }

async function start({ adminToken = ADMIN, awsRuntime } = {}) {
    const quiet = { error() {}, warn() {}, log() {} }
    const app = createApp({
        config: { ...baseConfig, adminToken },
        userRepository: createMemoryUserRepository(),
        galleryRepository: createMemoryGalleryRepository(),
        imageUrls: fakeSigner,
        awsRuntime,
        logger: quiet,
    })
    const server = await new Promise((resolve) => {
        const s = app.listen(0, () => resolve(s))
    })
    const url = `http://127.0.0.1:${server.address().port}`
    const request = async (method, path, { body, token = ADMIN } = {}) => {
        const headers = { "content-type": "application/json" }
        if (token !== null) headers.authorization = `Bearer ${token}`
        const res = await fetch(url + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
        return { status: res.status, body: await res.json().catch(() => null) }
    }
    return { request, close: () => new Promise((r) => server.close(r)) }
}

const runtime = (verify = async () => {}) =>
    createAwsRuntime({
        config: baseConfig,
        buildClients: (c) => ({ doc: { send: async () => ({}) }, s3: c?.accessKeyId ?? "env" }),
        verify,
        initialKeyId: "ASIAOLDKEY0000005678",
    })

describe("/admin/aws-credentials", () => {
    let api
    let rt
    before(async () => {
        rt = runtime()
        api = await start({ awsRuntime: rt })
    })
    after(() => api.close())

    test("needs the admin token", async () => {
        for (const token of [null, "", "wrong", `${ADMIN}x`]) {
            assert.equal((await api.request("POST", "/admin/aws-credentials", { body: NEW, token })).status, 401)
        }
        assert.equal(rt.status().source, "env")
    })

    test("GET shows the keys in use, masked", async () => {
        const res = await api.request("GET", "/admin/aws-credentials")
        assert.equal(res.status, 200)
        assert.equal(res.body.accessKeyId, "ASIA…5678")
        assert.equal(res.body.source, "env")
    })

    test("POST swaps the keys", async () => {
        const res = await api.request("POST", "/admin/aws-credentials", { body: NEW })
        assert.equal(res.status, 200)
        assert.equal(res.body.source, "admin")
        assert.equal(res.body.fingerprint, keyFingerprint(NEW.accessKeyId))
        assert.equal(rt.s3(), NEW.accessKeyId)
    })

    test("a malformed body is a 400 with the reason", async () => {
        const res = await api.request("POST", "/admin/aws-credentials", { body: { ...NEW, sessionToken: "" } })
        assert.equal(res.status, 400)
        assert.match(res.body.error, /sessionToken/)
    })
})

describe("/admin/aws-credentials edge cases", () => {
    test("not mounted without ADMIN_TOKEN", async () => {
        const api = await start({ adminToken: null, awsRuntime: runtime() })
        assert.equal((await api.request("GET", "/admin/aws-credentials")).status, 404)
        await api.close()
    })

    test("keys AWS rejects are a 400 with a hint, and change nothing", async () => {
        const rt = runtime(async () => {
            throw Object.assign(new Error("The security token included in the request is invalid."), { name: "UnrecognizedClientException" })
        })
        const api = await start({ awsRuntime: rt })
        const res = await api.request("POST", "/admin/aws-credentials", { body: NEW })
        assert.equal(res.status, 400)
        assert.match(res.body.hint, /recognise/)
        assert.equal(rt.status().source, "env")
        await api.close()
    })

    test("409 when the server has no AWS runtime", async () => {
        const api = await start({ awsRuntime: null })
        assert.equal((await api.request("GET", "/admin/aws-credentials")).status, 409)
        await api.close()
    })
})
