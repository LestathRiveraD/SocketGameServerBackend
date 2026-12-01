// npm run s3:cors  ->  lets browsers read drawings cross-origin (GET/HEAD only, any origin).
// Needed for the battle sprites' white-background cut-out (canvas getImageData) and web Share
// (fetch -> blob). The bucket stays private: only presigned URLs can read objects.
// Needs an IAM identity allowed to s3:PutBucketCORS (an admin, not sketchmon-server).

import "../src/env.js"
import { PutBucketCorsCommand, S3Client } from "@aws-sdk/client-s3"
import { failWith } from "../src/awsErrors.js"
import { loadConfig } from "../src/config.js"

let config
try {
    config = loadConfig()
} catch (err) {
    failWith(err)
}
if (!config.s3Bucket) {
    console.error("S3_BUCKET is not set.")
    process.exit(2)
}
const s3 = new S3Client({ region: config.awsRegion })
try {
  await s3.send(
    new PutBucketCorsCommand({
        Bucket: config.s3Bucket,
        CORSConfiguration: {
            CORSRules: [
                {
                    AllowedMethods: ["GET", "HEAD"],
                    AllowedOrigins: ["*"],
                    AllowedHeaders: ["*"],
                    ExposeHeaders: ["Content-Type", "Content-Length", "ETag"],
                    MaxAgeSeconds: 3600,
                },
            ],
        },
    }),
)
  console.log(`CORS set on ${config.s3Bucket}: GET/HEAD from any origin`)
} catch (err) {
    failWith(err)
} finally {
    s3.destroy()
}
