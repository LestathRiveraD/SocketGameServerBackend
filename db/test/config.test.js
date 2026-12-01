import assert from "node:assert/strict"
import { describe, test } from "node:test"
import { ConfigError, loadConfig } from "../src/config.js"

const base = {
    JWT_SECRET: "s".repeat(64),
    DDB_USERS_TABLE: "sketchmon-users",
    DDB_CREATURES_TABLE: "sketchmon-creatures",
    DDB_MATCHES_TABLE: "sketchmon-matches",
    S3_BUCKET: "sketchmon-drawings-heterogeneas",
}

describe("loadConfig", () => {
    test("reads the shared env names", () => {
        const c = loadConfig(base)
        assert.equal(c.port, 3000)
        assert.equal(c.awsRegion, "us-west-2")
        assert.equal(c.s3Bucket, "sketchmon-drawings-heterogeneas")
        assert.equal(c.imageUrlExpiresIn, 3600)
        assert.equal(loadConfig({ ...base, PORT: "8080" }).port, 8080)
    })

    test("names every missing variable", () => {
        assert.throws(() => loadConfig({}), (err) => {
            assert.ok(err instanceof ConfigError)
            assert.match(err.message, /JWT_SECRET/)
            assert.match(err.message, /DDB_USERS_TABLE/)
            return true
        })
        assert.throws(() => loadConfig({ ...base, JWT_SECRET: "  " }), /JWT_SECRET is not set/)
    })

    test("S3_BUCKET is optional", () => {
        const { S3_BUCKET, ...rest } = base
        assert.equal(loadConfig(rest).s3Bucket, null)
    })
})
