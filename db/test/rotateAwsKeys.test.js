import assert from "node:assert/strict"
import { describe, test } from "node:test"
import { isComplete, parseCredentialText, updateEnvText } from "../scripts/rotate-aws-keys.js"

const ID = "ASIAEXAMPLE000001234"
const SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
const TOKEN = "IQoJb3JpZ2luX2VjEXAMPLE+/abc=="
const creds = { accessKeyId: ID, secretAccessKey: SECRET, sessionToken: TOKEN }

describe("parseCredentialText", () => {
    test("the Learner Lab 'AWS CLI' block", () => {
        const text = `[default]\naws_access_key_id=${ID}\naws_secret_access_key=${SECRET}\naws_session_token=${TOKEN}\n`
        assert.deepEqual(parseCredentialText(text), creds)
    })

    test(".env, PowerShell, bash and cmd lines, with CRLF and spaces", () => {
        for (const text of [
            `AWS_ACCESS_KEY_ID=${ID}\r\nAWS_SECRET_ACCESS_KEY=${SECRET}\r\nAWS_SESSION_TOKEN=${TOKEN}\r\n`,
            `$Env:AWS_ACCESS_KEY_ID="${ID}"\n$Env:AWS_SECRET_ACCESS_KEY="${SECRET}"\n$Env:AWS_SESSION_TOKEN="${TOKEN}"`,
            `export AWS_ACCESS_KEY_ID='${ID}'\nexport AWS_SECRET_ACCESS_KEY='${SECRET}'\nexport AWS_SESSION_TOKEN='${TOKEN}'`,
            `set AWS_ACCESS_KEY_ID=${ID}\nset AWS_SECRET_ACCESS_KEY=${SECRET}\nset AWS_SESSION_TOKEN=${TOKEN}`,
            `aws_access_key_id = ${ID}\naws_secret_access_key = ${SECRET}\naws_session_token = ${TOKEN}`,
        ]) {
            assert.deepEqual(parseCredentialText(text), creds, text)
        }
    })

    test("isComplete waits for the token of temporary keys", () => {
        assert.equal(isComplete({ accessKeyId: ID, secretAccessKey: SECRET }), false)
        assert.equal(isComplete(creds), true)
        assert.equal(isComplete({ accessKeyId: "AKIAPERMANENT0001234", secretAccessKey: SECRET }), true)
        assert.equal(isComplete({}), false)
    })
})

describe("updateEnvText", () => {
    test("replaces the 3 lines in place and keeps everything else, CRLF included", () => {
        const before = [
            "# comment",
            "JWT_SECRET=keep",
            "AWS_REGION=us-west-2",
            "AWS_ACCESS_KEY_ID=ASIAOLD",
            "AWS_SECRET_ACCESS_KEY=old",
            "AWS_SESSION_TOKEN=oldtok",
            "S3_BUCKET=b",
            "",
        ].join("\r\n")
        const after = updateEnvText(before, creds)
        assert.equal(
            after,
            [
                "# comment",
                "JWT_SECRET=keep",
                "AWS_REGION=us-west-2",
                `AWS_ACCESS_KEY_ID=${ID}`,
                `AWS_SECRET_ACCESS_KEY=${SECRET}`,
                `AWS_SESSION_TOKEN=${TOKEN}`,
                "S3_BUCKET=b",
                "",
            ].join("\r\n"),
        )
    })

    test("appends missing names, keeps `export`, drops duplicates", () => {
        const after = updateEnvText("export AWS_ACCESS_KEY_ID=x\nAWS_ACCESS_KEY_ID=dup\nJWT_SECRET=s\n\n", creds)
        assert.equal(after, `export AWS_ACCESS_KEY_ID=${ID}\nJWT_SECRET=s\nAWS_SECRET_ACCESS_KEY=${SECRET}\nAWS_SESSION_TOKEN=${TOKEN}\n`)
    })

    test("an empty file gets the 3 lines", () => {
        assert.equal(updateEnvText("", creds), `AWS_ACCESS_KEY_ID=${ID}\nAWS_SECRET_ACCESS_KEY=${SECRET}\nAWS_SESSION_TOKEN=${TOKEN}\n`)
    })
})
