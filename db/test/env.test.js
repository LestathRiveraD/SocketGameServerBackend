import assert from "node:assert/strict"
import { mkdtempSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { describe, test } from "node:test"
import { explainAwsError } from "../src/awsErrors.js"
import { describeCredentials } from "../src/awsInfo.js"
import { loadEnvFiles, parseEnv } from "../src/env.js"

describe("env files", () => {
    test("parses Windows files: BOM, CRLF, quotes, export, comments", () => {
        const text = '﻿JWT_SECRET=abc\r\n# comment\r\nexport AWS_REGION="us-west-2"\r\nS3_BUCKET = \'b\'\r\n\r\n'
        assert.deepEqual(parseEnv(text), { JWT_SECRET: "abc", AWS_REGION: "us-west-2", S3_BUCKET: "b" })
    })

    test("db/.env wins over the root file; real env wins over both; empty env vars don't hide files", () => {
        const dir = mkdtempSync(join(tmpdir(), "env-"))
        writeFileSync(join(dir, "root.env"), "A=root\nB=root\nC=root\nD=root\n")
        writeFileSync(join(dir, "db.env"), "B=db\nC=db\n")
        const env = { C: "real", D: "" }
        loadEnvFiles([join(dir, "root.env"), join(dir, "db.env"), join(dir, "missing.env")], env, { warn: false })
        assert.deepEqual(env, { A: "root", B: "db", C: "real", D: "root" })
    })
})

test("warns when the shell overrides .env, without printing secret values", (t) => {
    const dir = mkdtempSync(join(tmpdir(), "env-"))
    writeFileSync(join(dir, ".env"), "AWS_REGION=us-west-2\nAWS_SECRET_ACCESS_KEY=fromfile\n")
    const lines = []
    t.mock.method(console, "warn", (msg) => lines.push(msg))
    const env = { AWS_REGION: "us-west-1", AWS_SECRET_ACCESS_KEY: "fromshell" }
    loadEnvFiles([join(dir, ".env")], env, { warn: true })
    assert.equal(env.AWS_REGION, "us-west-1")
    assert.match(lines[0], /AWS_REGION \(shell: us-west-1, \.env: us-west-2\), AWS_SECRET_ACCESS_KEY/)
    assert.ok(!lines[0].includes("fromshell") && !lines[0].includes("fromfile"))
})

describe("AWS error hints", () => {
    const err = (name, message = "") => Object.assign(new Error(message), { name })
    test("known problems get a hint", () => {
        assert.match(explainAwsError(err("CredentialsProviderError", "Could not load credentials from any providers")), /No AWS credentials/)
        assert.match(explainAwsError(err("ExpiredTokenException", "The security token included in the request is expired")), /expired/)
        assert.match(explainAwsError(err("UnrecognizedClientException", "The security token included in the request is invalid.")), /AWS_SESSION_TOKEN/)
        assert.match(explainAwsError(err("AccessDeniedException", "User is not authorized")), /us-east-1 and us-west-2/)
        assert.match(explainAwsError(err("Error", "getaddrinfo ENOTFOUND dynamodb.us-west-2.amazonaws.com")), /reach AWS/)
        assert.equal(explainAwsError(err("Weird", "nothing")), null)
    })

    test("credential summary never prints the secret", () => {
        const line = describeCredentials({ awsRegion: "us-west-2" }, { AWS_ACCESS_KEY_ID: "ASIAABCDEFGHIJKLMNOP", AWS_SECRET_ACCESS_KEY: "topsecret" })
        assert.equal(line, "AWS: temporary keys ASIA…MNOP WITHOUT AWS_SESSION_TOKEN, region us-west-2")
        assert.ok(!line.includes("topsecret"))
    })
})
