import "./src/env.js"
import { createApp } from "./src/app.js"
import { ConfigError, loadConfig } from "./src/config.js"
import { describeCredentials } from "./src/awsInfo.js"
import { awsClientBuilder, awsClientVerifier } from "./src/awsClients.js"
import { createAwsRuntime } from "./src/awsCredentials.js"
import { createDynamoUserRepository } from "./src/repositories/dynamoUserRepository.js"
import { createDynamoGalleryRepository } from "./src/repositories/dynamoGalleryRepository.js"
import { createImageUrlSigner } from "./src/storage/imageUrls.js"

let config
try {
    config = loadConfig()
} catch (err) {
    if (err instanceof ConfigError) {
        console.error(`error: ${err.message}\nCopy .env.example to .env (repo root) and fill it in.`)
        process.exit(2)
    }
    throw err
}

console.log(describeCredentials(config))
// The AWS clients can be swapped at runtime (POST /admin/aws-credentials, scripts/rotate-aws-keys.js):
// the repositories and the signer always go through `awsRuntime`.
const awsRuntime = createAwsRuntime({
    config,
    buildClients: awsClientBuilder(config),
    verify: awsClientVerifier(config),
    initialKeyId: process.env.AWS_ACCESS_KEY_ID ?? "",
})
const doc = awsRuntime.doc
const userRepository = createDynamoUserRepository({ doc, tableName: config.usersTable })
const galleryRepository = createDynamoGalleryRepository({ doc, tableName: config.creaturesTable })
const imageUrls = createImageUrlSigner({
    getClient: awsRuntime.s3,
    bucket: config.s3Bucket,
    expiresIn: config.imageUrlExpiresIn,
})

if (!config.s3Bucket) {
    console.warn("S3_BUCKET is not set; gallery entries will have imageUrl: null")
}

const app = createApp({ config, userRepository, galleryRepository, imageUrls, awsRuntime })
if (config.adminToken) console.log("Admin route on: POST /admin/aws-credentials swaps the AWS keys without a redeploy.")

app.listen(config.port, () => {
    console.log(`API listening on http://localhost:${config.port}`)
})
