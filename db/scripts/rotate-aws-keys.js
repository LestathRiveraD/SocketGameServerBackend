#!/usr/bin/env node
// Swap the AWS Academy Learner Lab keys on the running servers, without a redeploy.
//
//   cd db
//   npm run aws:keys                 paste the "AWS CLI" block from Learner Lab, then:
//                                    1. writes the 3 values into ../.env (local dev keeps working)
//                                    2. wakes each service in ADMIN_URLS and sends them the keys
//   npm run aws:keys -- --clipboard  same, reading the block from the clipboard (Windows/macOS/Linux)
//   npm run aws:keys -- --file lab.txt
//   npm run aws:keys -- --from-env   send the keys already in .env (after editing it by hand)
//   npm run aws:keys -- --status     which keys each service is using right now
//   npm run aws:keys -- --watch      keep checking every 5 min: keeps the free tier awake, and
//                                    resends the keys if a service restarted with old ones
//   --every <s>    how often --watch checks (default 300)
//   --url <base>   (repeatable) instead of ADMIN_URLS, e.g. --url http://localhost:5000
//   --no-env-file  don't write ../.env
//
// Needs in ../.env (or db/.env, or the shell):
//   ADMIN_TOKEN=<same value as in the Render env group>
//   ADMIN_URLS=https://sketchmon-game.onrender.com,https://sketchmon-api.onrender.com
//
// The keys only live in the services' memory: a deploy or a restart goes back to the Render
// env group's values. Run this again then (or keep --watch running during a demo).

import { execFileSync } from "node:child_process"
import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { createInterface } from "node:readline"
import { fileURLToPath, pathToFileURL } from "node:url"
import { keyFingerprint, maskKey, parseCredentials } from "../src/awsCredentials.js"
import { parseEnv } from "../src/env.js"

const ROOT_ENV = join(dirname(fileURLToPath(import.meta.url)), "..", "..", ".env")
const NAMES = { aws_access_key_id: "accessKeyId", aws_secret_access_key: "secretAccessKey", aws_session_token: "sessionToken" }
const ENV_NAMES = { accessKeyId: "AWS_ACCESS_KEY_ID", secretAccessKey: "AWS_SECRET_ACCESS_KEY", sessionToken: "AWS_SESSION_TOKEN" }
const WAKE_TIMEOUT_MS = 120_000 // Render's free tier takes up to ~1 min to wake up
const WATCH_EVERY_S = 300 // --every <seconds> to change

// ---- text in: the Learner Lab block, a .env, PowerShell lines… ---------------------------------

/**
 * Finds the 3 values in whatever was pasted:
 *   aws_access_key_id=ASIA...            (Learner Lab "AWS CLI: Show", ~/.aws/credentials)
 *   AWS_ACCESS_KEY_ID=ASIA...            (.env)
 *   $Env:AWS_ACCESS_KEY_ID="ASIA..."     (PowerShell)   export / set ... (bash, cmd)
 * Returns { accessKeyId, secretAccessKey, sessionToken } with whatever was found.
 */
export function parseCredentialText(text) {
    const found = {}
    const line = /(aws_access_key_id|aws_secret_access_key|aws_session_token)\s*[=:]\s*["']?([^"'\s]+)/gi
    for (const [, name, value] of String(text).matchAll(line)) {
        found[NAMES[name.toLowerCase()]] = value
    }
    return found
}

/** Enough to stop reading the paste: id + secret, and the token when the id is temporary. */
export function isComplete(found) {
    if (!found.accessKeyId || !found.secretAccessKey) return false
    return !found.accessKeyId.startsWith("ASIA") || Boolean(found.sessionToken)
}

// ---- .env out: replace the 3 lines in place, keep everything else ----------------------------

function readText(path) {
    const data = readFileSync(path)
    if (data[0] === 0xff && data[1] === 0xfe) return { text: data.subarray(2).toString("utf16le"), encoding: "utf16le" }
    const bom = data[0] === 0xef && data[1] === 0xbb && data[2] === 0xbf
    return { text: data.subarray(bom ? 3 : 0).toString("utf8"), encoding: bom ? "utf8-bom" : "utf8" }
}

function writeText(path, text, encoding) {
    const body =
        encoding === "utf16le"
            ? Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(text, "utf16le")])
            : Buffer.concat([encoding === "utf8-bom" ? Buffer.from([0xef, 0xbb, 0xbf]) : Buffer.alloc(0), Buffer.from(text, "utf8")])
    const tmp = `${path}.tmp-${process.pid}`
    writeFileSync(tmp, body)
    renameSync(tmp, path)
}

/** Sets AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_SESSION_TOKEN in .env text. */
export function updateEnvText(text, creds) {
    const eol = text.includes("\r\n") ? "\r\n" : "\n"
    const lines = text.length ? text.split(/\r?\n/) : []
    const values = {
        AWS_ACCESS_KEY_ID: creds.accessKeyId,
        AWS_SECRET_ACCESS_KEY: creds.secretAccessKey,
        AWS_SESSION_TOKEN: creds.sessionToken ?? "",
    }
    const done = new Set()
    const out = lines.map((line) => {
        const m = /^\s*(export\s+)?([A-Z_]+)\s*=/.exec(line)
        if (!m || !(m[2] in values)) return line
        if (done.has(m[2])) return null // a duplicate line would win later; drop it
        done.add(m[2])
        return `${m[1] ?? ""}${m[2]}=${values[m[2]]}`
    })
    const result = out.filter((l) => l !== null)
    const missing = Object.keys(values).filter((k) => !done.has(k))
    if (missing.length) {
        while (result.length && result.at(-1) === "") result.pop()
        result.push(...missing.map((k) => `${k}=${values[k]}`), "")
    }
    return result.join(eol)
}

// ---- getting the keys ----------------------------------------------------------------------

function readClipboard() {
    const tries =
        process.platform === "win32"
            ? [["powershell.exe", ["-NoProfile", "-Command", "Get-Clipboard -Raw"]]]
            : process.platform === "darwin"
              ? [["pbpaste", []]]
              : [["wl-paste", []], ["xclip", ["-selection", "clipboard", "-o"]], ["xsel", ["--clipboard", "--output"]]]
    for (const [cmd, args] of tries) {
        try {
            return execFileSync(cmd, args, { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] })
        } catch {
            /* next */
        }
    }
    throw new Error("Couldn't read the clipboard. Paste the block instead (run without --clipboard).")
}

async function readPaste() {
    console.log("Learner Lab -> AWS Details -> AWS CLI: Show. Copy the whole block and paste it here:")
    const rl = createInterface({ input: process.stdin, terminal: false })
    let text = ""
    for await (const line of rl) {
        text += `${line}\n`
        const found = parseCredentialText(text)
        if (isComplete(found)) {
            rl.close()
            return text
        }
        if (!line.trim() && text.trim()) break // a blank line after something: done
    }
    return text
}

/** The keys in ../.env itself (what this script writes); a leftover shell variable mustn't hide them. */
function fromEnvFile() {
    const file = existsSync(ROOT_ENV) ? parseEnv(readText(ROOT_ENV).text) : {}
    const pick = (name) => file[name] || process.env[name] || ""
    return {
        accessKeyId: pick("AWS_ACCESS_KEY_ID"),
        secretAccessKey: pick("AWS_SECRET_ACCESS_KEY"),
        sessionToken: pick("AWS_SESSION_TOKEN"),
    }
}

// ---- talking to the services --------------------------------------------------------------

async function http(method, url, { token, body, timeoutMs = 20_000 } = {}) {
    const headers = { accept: "application/json" }
    if (token) headers.authorization = `Bearer ${token}`
    if (body) headers["content-type"] = "application/json"
    const res = await fetch(url, {
        method,
        headers,
        body: body ? JSON.stringify(body) : undefined,
        signal: AbortSignal.timeout(timeoutMs),
    })
    const json = await res.json().catch(() => null)
    return { status: res.status, body: json }
}

async function wake(base) {
    const started = Date.now()
    let said = false
    while (Date.now() - started < WAKE_TIMEOUT_MS) {
        try {
            const res = await http("GET", `${base}/health`, { timeoutMs: 30_000 })
            if (res.status === 200) return true
        } catch {
            /* still asleep or unreachable */
        }
        if (!said) {
            console.log(`  ${base}: waking up (Render's free tier can take a minute)…`)
            said = true
        }
        await new Promise((r) => setTimeout(r, 3000))
    }
    return false
}

function explainStatus(status, body) {
    if (status === 401) return "ADMIN_TOKEN doesn't match the one this service has (Render env group sketchmon-shared)."
    if (status === 404) return "No admin route: ADMIN_TOKEN isn't set on this service, or it runs a deploy from before this feature."
    if (status === 409) return "AWS is off on this service (no S3_BUCKET / DDB_* tables), nothing to rotate."
    return [body?.error, body?.hint].filter(Boolean).join(" ") || `HTTP ${status}`
}

const label = (body, base) => (body?.service ? `${body.service.padEnd(4)} ${base}` : base)

async function push(base, token, creds) {
    if (!(await wake(base))) return { ok: false, line: `FAIL ${base}: no answer on /health after ${WAKE_TIMEOUT_MS / 1000} s.` }
    try {
        const { status, body } = await http("POST", `${base}/admin/aws-credentials`, { token, body: creds, timeoutMs: 30_000 })
        if (status === 200) {
            const extra = body.account ? `, account ${body.account}` : ""
            return { ok: true, line: `OK   ${label(body, base)}: now using ${body.accessKeyId}${extra}` }
        }
        return { ok: false, line: `FAIL ${base}: ${explainStatus(status, body)}` }
    } catch (err) {
        return { ok: false, line: `FAIL ${base}: ${err.message}` }
    }
}

async function status(base, token, localKeyId) {
    try {
        const { status: code, body } = await http("GET", `${base}/admin/aws-credentials`, { token, timeoutMs: 60_000 })
        if (code !== 200) return { ok: false, line: `FAIL ${base}: ${explainStatus(code, body)}` }
        const same = localKeyId && body.fingerprint === keyFingerprint(localKeyId)
        const when = body.updatedAt ? `sent ${new Date(body.updatedAt).toLocaleString()}` : "from its Render env vars"
        const match = !localKeyId ? "" : same ? " = your .env" : "  <- NOT your .env keys (restarted? run aws:keys again)"
        return { ok: true, same, body, line: `     ${label(body, base)}: ${body.accessKeyId} (${when})${match}` }
    } catch (err) {
        return { ok: false, line: `FAIL ${base}: ${err.message}` }
    }
}

// ---- main ---------------------------------------------------------------------------------

function parseArgs(argv) {
    const args = { every: WATCH_EVERY_S, urls: [], file: null, clipboard: false, fromEnv: false, status: false, watch: false, envFile: true }
    for (let i = 0; i < argv.length; i++) {
        const a = argv[i]
        if (a === "--url") args.urls.push(argv[++i])
        else if (a === "--file") args.file = argv[++i]
        else if (a === "--clipboard") args.clipboard = true
        else if (a === "--from-env") args.fromEnv = true
        else if (a === "--status") args.status = true
        else if (a === "--watch") args.watch = true
        else if (a === "--every") args.every = Math.max(10, Number(argv[++i]) || WATCH_EVERY_S)
        else if (a === "--no-env-file") args.envFile = false
        else if (a === "-h" || a === "--help") args.help = true
        else throw new Error(`Unknown option ${a} (try --help).`)
    }
    return args
}

function fail(message) {
    console.error(`error: ${message}`)
    process.exit(1)
}

async function main() {
    let args
    try {
        args = parseArgs(process.argv.slice(2))
    } catch (err) {
        fail(err.message)
    }
    if (args.help) {
        console.log(readFileSync(fileURLToPath(import.meta.url), "utf8").split("\n").slice(1, 26).map((l) => l.replace(/^\/\/ ?/, "")).join("\n"))
        return
    }

    const token = (process.env.ADMIN_TOKEN ?? "").trim()
    const urls = (args.urls.length ? args.urls : (process.env.ADMIN_URLS ?? "").split(","))
        .map((u) => u?.trim().replace(/\/+$/, ""))
        .filter(Boolean)
    if (!token) fail("ADMIN_TOKEN is not set. Put the same value as in the Render env group in .env (repo root).")
    if (!urls.length) fail("No services to update. Set ADMIN_URLS=https://<game>.onrender.com,https://<api>.onrender.com in .env, or pass --url.")

    if (args.status && !args.watch) {
        const localKey = fromEnvFile().accessKeyId
        console.log(`Local .env: ${localKey ? maskKey(localKey) : "(no AWS_ACCESS_KEY_ID)"}`)
        const results = await Promise.all(urls.map((u) => status(u, token, localKey)))
        results.forEach((r) => console.log(r.line))
        process.exit(results.every((r) => r.ok) ? 0 : 1)
    }

    // 1. the keys
    let creds
    try {
        const needInput = !args.fromEnv && !(args.watch && !args.file && !args.clipboard)
        const raw = !needInput ? null : args.file ? readFileSync(args.file, "utf8") : args.clipboard ? readClipboard() : await readPaste()
        creds = parseCredentials(raw === null ? fromEnvFile() : { sessionToken: "", ...parseCredentialText(raw) })
    } catch (err) {
        fail(`${err.message}${err.hint ? `\n       ${err.hint}` : ""}`)
    }
    console.log(`Keys: ${maskKey(creds.accessKeyId)}${creds.sessionToken ? " + session token" : ""}`)

    // 2. local .env
    if (args.envFile && !args.fromEnv && !(args.watch && !args.file && !args.clipboard)) {
        if (existsSync(ROOT_ENV)) {
            const { text, encoding } = readText(ROOT_ENV)
            writeText(ROOT_ENV, updateEnvText(text, creds), encoding)
            console.log(`Updated ${ROOT_ENV} (restart local servers to pick it up).`)
        } else {
            console.log(`No ${ROOT_ENV}; skipped (copy .env.example to .env to keep local dev in sync).`)
        }
    }

    // 3. the running services
    const results = await Promise.all(urls.map((u) => push(u, token, creds)))
    results.forEach((r) => console.log(r.line))
    if (!args.watch) {
        if (results.every((r) => r.ok)) console.log("Done. No redeploy needed. A deploy or restart reverts to the Render env vars: run this again then.")
        process.exit(results.every((r) => r.ok) ? 0 : 1)
    }

    // 4. --watch: every few minutes, check each service still has these keys; resend if not.
    console.log(`Watching every ${args.every} s (Ctrl+C to stop). This also keeps the free tier awake.`)
    for (;;) {
        await new Promise((r) => setTimeout(r, args.every * 1000))
        for (const base of urls) {
            const s = await status(base, token, creds.accessKeyId)
            const stamp = new Date().toLocaleTimeString()
            if (s.ok && s.same) continue
            console.log(`[${stamp}] ${s.line.trim()}`)
            const r = await push(base, token, creds)
            console.log(`[${stamp}] ${r.line}`)
        }
    }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
    main().catch((err) => fail(err?.message ?? String(err)))
}
