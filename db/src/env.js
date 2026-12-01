// Loads ../.env (repo root, shared with the game server) and then db/.env into process.env.
// Real environment variables always win (Render sets them in the dashboard); db/.env wins over
// the root file. Works on any Node version (no --env-file flags) and with Windows-written files
// (UTF-8 BOM, CRLF). Import this module first: `import "./src/env.js"`.

import { existsSync, readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const DB_DIR = join(dirname(fileURLToPath(import.meta.url)), "..")

/** KEY=VALUE lines; # comments, blank lines, `export ` prefixes and surrounding quotes handled. */
export function parseEnv(text) {
    const values = {}
    for (const raw of text.replace(/^﻿/, "").split(/\r?\n/)) {
        let line = raw.trim()
        if (line.startsWith("export ")) line = line.slice(7).trim()
        if (!line || line.startsWith("#") || !line.includes("=")) continue
        const at = line.indexOf("=")
        const key = line.slice(0, at).trim()
        let value = line.slice(at + 1).trim()
        if (value.length >= 2 && (value[0] === '"' || value[0] === "'") && value.at(-1) === value[0]) {
            value = value.slice(1, -1)
        }
        values[key] = value
    }
    return values
}

export function loadEnvFiles(files = [join(DB_DIR, "..", ".env"), join(DB_DIR, ".env")], env = process.env, { warn = !process.env.RENDER } = {}) {
    const fromFiles = {}
    for (const file of files) {
        if (existsSync(file)) Object.assign(fromFiles, parseEnv(readFileSync(file, "utf8")))
    }
    const overridden = []
    for (const [key, value] of Object.entries(fromFiles)) {
        if (env[key] === undefined || env[key] === "") env[key] = value
        else if (env[key] !== value && value !== "") overridden.push(key)
    }
    if (overridden.length && warn) {
        // Only names (and the region, which isn't secret) are printed, never key values.
        const shown = overridden.map((k) => (k === "AWS_REGION" ? `AWS_REGION (shell: ${env[k]}, .env: ${fromFiles[k]})` : k))
        console.warn(
            `warning: these variables are set in your shell and override .env: ${shown.join(", ")}.\n` +
                "         PowerShell: Remove-Item Env:NAME  (macOS/Linux: unset NAME) to use the .env values.",
        )
    }
    return fromFiles
}

loadEnvFiles()
