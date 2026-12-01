import assert from "node:assert/strict"
import { describe, test } from "node:test"
import { CredentialError, createAwsRuntime, keyFingerprint, maskKey, parseCredentials } from "../src/awsCredentials.js"

const NEW = { accessKeyId: "ASIANEWKEY0000001234", secretAccessKey: "s".repeat(40), sessionToken: "t".repeat(900) }

function runtime({ fail = null } = {}) {
    const built = []
    const rt = createAwsRuntime({
        config: { awsRegion: "us-west-2" },
        buildClients: (creds) => {
            const id = creds?.accessKeyId ?? "env"
            built.push(id)
            return { doc: { send: async (cmd) => ({ by: id, cmd }) }, s3: `s3:${id}` }
        },
        verify: async () => {
            if (fail) throw fail
        },
        initialKeyId: "ASIAOLDKEY0000005678",
        now: () => 1234,
    })
    return { rt, built }
}

describe("parseCredentials", () => {
    test("accepts lab keys and trims them", () => {
        assert.deepEqual(parseCredentials({ ...NEW, accessKeyId: ` ${NEW.accessKeyId} ` }), NEW)
        assert.equal(parseCredentials({ accessKeyId: "AKIAPERMANENT0001234", secretAccessKey: "x" }).sessionToken, "")
        assert.equal(parseCredentials({ accessKeyId: "AKIAPERMANENT0001234", secretAccessKey: "x", sessionToken: null }).sessionToken, "")
    })

    for (const [name, body] of [
        ["null", null],
        ["array", []],
        ["empty", {}],
        ["lowercase id", { ...NEW, accessKeyId: "asia-nope" }],
        ["empty secret", { ...NEW, secretAccessKey: "" }],
        ["secret with space", { ...NEW, secretAccessKey: "a b" }],
        ["ASIA without token", { ...NEW, sessionToken: "" }],
        ["huge token", { ...NEW, sessionToken: "x".repeat(5000) }],
        ["number id", { ...NEW, accessKeyId: 5 }],
    ]) {
        test(`rejects ${name}`, () => assert.throws(() => parseCredentials(body), CredentialError))
    }

    test("mask and fingerprint never show the whole key", () => {
        assert.equal(maskKey(NEW.accessKeyId), "ASIA…1234")
        assert.match(keyFingerprint(NEW.accessKeyId), /^[0-9a-f]{12}$/)
        assert.equal(keyFingerprint(""), "")
    })
})

describe("createAwsRuntime", () => {
    test("starts on the environment's keys", async () => {
        const { rt, built } = runtime()
        assert.deepEqual(built, ["env"])
        assert.equal((await rt.doc.send("Get")).by, "env")
        assert.equal(rt.s3(), "s3:env")
        assert.deepEqual(rt.status(), {
            service: "api",
            source: "env",
            accessKeyId: "ASIA…5678",
            fingerprint: keyFingerprint("ASIAOLDKEY0000005678"),
            updatedAt: null,
            region: "us-west-2",
        })
    })

    test("rotate swaps the clients the repositories and the signer use", async () => {
        const { rt } = runtime()
        const doc = rt.doc // what the repositories captured at startup
        const status = await rt.rotate(NEW)
        assert.equal((await doc.send("Get")).by, NEW.accessKeyId)
        assert.equal(rt.s3(), `s3:${NEW.accessKeyId}`)
        assert.equal(status.source, "admin")
        assert.equal(status.fingerprint, keyFingerprint(NEW.accessKeyId))
        assert.equal(status.updatedAt, 1234)
        assert.ok(!JSON.stringify(status).includes(NEW.secretAccessKey))
    })

    test("keys AWS rejects change nothing and come back with a hint", async () => {
        const err = Object.assign(new Error("The security token included in the request is expired"), { name: "ExpiredTokenException" })
        const { rt } = runtime({ fail: err })
        await assert.rejects(rt.rotate(NEW), (e) => {
            assert.ok(e instanceof CredentialError)
            assert.match(e.hint, /expired/)
            return true
        })
        assert.equal(rt.status().source, "env")
        assert.equal(rt.s3(), "s3:env")
    })

    test("a failed rotation doesn't block the next one", async () => {
        let fail = true
        const rt = createAwsRuntime({
            config: { awsRegion: "us-west-2" },
            buildClients: (c) => ({ doc: { send: async () => c?.accessKeyId }, s3: c?.accessKeyId }),
            verify: async () => {
                if (fail) throw new Error("InvalidClientTokenId")
            },
        })
        await assert.rejects(rt.rotate(NEW))
        fail = false
        assert.equal((await rt.rotate(NEW)).source, "admin")
    })
})
