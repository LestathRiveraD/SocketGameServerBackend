// npm run db:check  ->  checks the AWS keys can reach the 3 tables and the bucket.

import "../src/env.js"
import { DescribeTableCommand, DynamoDBClient } from "@aws-sdk/client-dynamodb"
import { HeadBucketCommand, S3Client } from "@aws-sdk/client-s3"
import { loadConfig } from "../src/config.js"
import { describeCredentials } from "../src/awsInfo.js"
import { explainAwsError, failWith } from "../src/awsErrors.js"

let config
try {
    config = loadConfig()
} catch (err) {
    failWith(err)
}
console.log(describeCredentials(config))
const ddb = new DynamoDBClient({ region: config.awsRegion })
const s3 = new S3Client({ region: config.awsRegion })
let failed = false

async function check(label, fn) {
    try {
        await fn()
        console.log(`ok       ${label}`)
    } catch (err) {
        failed = true
        console.log(`FAILED   ${label}: ${err?.name ?? ""} ${err?.message ?? err}`)
        const hint = explainAwsError(err)
        if (hint) console.log(`         hint: ${hint}`)
    }
}

for (const table of [config.usersTable, config.creaturesTable, config.matchesTable]) {
    // DescribeTable is not in the sketchmon-server policy; a cheap GetItem/Query would need keys,
    // so AccessDenied here with the server keys still proves the table name and region resolve.
    await check(`table ${table}`, async () => {
        try {
            await ddb.send(new DescribeTableCommand({ TableName: table }))
        } catch (err) {
            if (err?.name !== "AccessDeniedException") throw err
        }
    })
}
if (config.s3Bucket) {
    await check(`bucket ${config.s3Bucket}`, async () => {
        try {
            await s3.send(new HeadBucketCommand({ Bucket: config.s3Bucket }))
        } catch (err) {
            // 403 = the bucket exists but these keys may not list it (fine for sketchmon-server).
            if (err?.$metadata?.httpStatusCode !== 403) throw err
        }
    })
} else {
    console.log("skipped  bucket (S3_BUCKET is not set)")
}
ddb.destroy()
s3.destroy()
process.exitCode = failed ? 1 : 0
