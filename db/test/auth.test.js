import assert from "node:assert/strict"
import { after, before, describe, test } from "node:test"
import jwt from "jsonwebtoken"
import { SECRET, startApp } from "./helpers.js"

describe("auth routes", () => {
    let api
    before(async () => {
        api = await startApp()
    })
    after(() => api.close())

    test("health", async () => {
        assert.deepEqual(await api.request("GET", "/health"), { status: 200, body: { ok: true } })
    })

    test("register returns a token the game server accepts", async () => {
        const res = await api.request("POST", "/api/auth/register", { body: { username: "Ada_1", password: "hunter22!" } })
        assert.equal(res.status, 201)
        assert.equal(res.body.user.username, "Ada_1")
        assert.match(res.body.user.userId, /^u_[0-9a-f-]{36}$/)
        const claims = jwt.verify(res.body.token, SECRET, { algorithms: ["HS256"] })
        assert.equal(claims.sub, res.body.user.userId)
        assert.equal(claims.username, "Ada_1")
        assert.equal(claims.exp - claims.iat, 7 * 24 * 3600) // game server requires sub + exp
        const stored = await api.users.getByUsername("ada_1")
        assert.notEqual(stored.passwordHash, "hunter22!")
    })

    test("duplicate usernames are refused, case-insensitively", async () => {
        await api.request("POST", "/api/auth/register", { body: { username: "Grace", password: "password1" } })
        const res = await api.request("POST", "/api/auth/register", { body: { username: "GRACE", password: "password2" } })
        assert.deepEqual(res, { status: 409, body: { error: "That username is taken." } })
    })

    for (const [body, message] of [
        [{ username: "ab", password: "password1" }, "Username must be 3-16 characters."],
        [{ username: "a".repeat(17), password: "password1" }, "Username must be 3-16 characters."],
        [{ username: "no spaces", password: "password1" }, "Username can only use letters, numbers and _."],
        [{ username: "okname", password: "short" }, "Password must be at least 8 characters."],
        [{ password: "password1" }, "Username is required."],
        [{ username: "okname" }, "Password is required."],
    ]) {
        test(`register validation: ${message}`, async () => {
            assert.deepEqual(await api.request("POST", "/api/auth/register", { body }), { status: 400, body: { error: message } })
        })
    }

    test("invalid JSON is a 400", async () => {
        const res = await api.request("POST", "/api/auth/register", { raw: "{nope", body: undefined })
        assert.equal(res.status, 400)
    })

    test("login works with any letter case and returns the display name", async () => {
        await api.request("POST", "/api/auth/register", { body: { username: "Linus", password: "penguins1" } })
        const res = await api.request("POST", "/api/auth/login", { body: { username: "linus", password: "penguins1" } })
        assert.equal(res.status, 200)
        assert.equal(res.body.user.username, "Linus")
        assert.ok(res.body.token)
    })

    test("bad logins all get the same 401", async () => {
        const wrong = await api.request("POST", "/api/auth/login", { body: { username: "Linus", password: "penguins2" } })
        const unknown = await api.request("POST", "/api/auth/login", { body: { username: "nobody", password: "penguins1" } })
        const malformed = await api.request("POST", "/api/auth/login", { body: { username: "x" } })
        for (const res of [wrong, unknown, malformed]) {
            assert.deepEqual(res, { status: 401, body: { error: "Wrong username or password." } })
        }
    })

    test("/api/me needs a valid, unexpired token", async () => {
        const reg = await api.request("POST", "/api/auth/register", { body: { username: "Me_Me", password: "password1" } })
        const ok = await api.request("GET", "/api/me", { token: reg.body.token })
        assert.deepEqual(ok, { status: 200, body: reg.body.user })

        assert.equal((await api.request("GET", "/api/me")).status, 401)
        assert.equal((await api.request("GET", "/api/me", { token: "garbage" })).status, 401)
        const foreign = jwt.sign({ sub: "u_x", username: "x" }, "other-secret", { expiresIn: "7d" })
        assert.equal((await api.request("GET", "/api/me", { token: foreign })).status, 401)
        const expired = jwt.sign({ sub: "u_x", username: "x", exp: Math.floor(Date.now() / 1000) - 10 }, SECRET)
        assert.equal((await api.request("GET", "/api/me", { token: expired })).status, 401)
        const noExp = jwt.sign({ sub: "u_x", username: "x" }, SECRET)
        assert.equal((await api.request("GET", "/api/me", { token: noExp })).status, 401)
    })

    test("unknown routes are a JSON 404", async () => {
        assert.deepEqual(await api.request("GET", "/api/nope"), { status: 404, body: { error: "Not found." } })
    })
})
