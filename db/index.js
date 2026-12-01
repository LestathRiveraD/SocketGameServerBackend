import "./src/env.js"
import { DynamoDBClient } from "@aws-sdk/client-dynamodb"
import { DynamoDBDocumentClient } from "@aws-sdk/lib-dynamodb"
import { S3Client } from "@aws-sdk/client-s3"
import { createApp } from "./src/app.js"
import { ConfigError, loadConfig } from "./src/config.js"
import { describeCredentials } from "./src/awsInfo.js"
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
const client = new DynamoDBClient({ region: config.awsRegion })
const doc = DynamoDBDocumentClient.from(client, { marshallOptions: { removeUndefinedValues: true } })
const userRepository = createDynamoUserRepository({ doc, tableName: config.usersTable })
const galleryRepository = createDynamoGalleryRepository({ doc, tableName: config.creaturesTable })
const imageUrls = createImageUrlSigner({
    client: new S3Client({ region: config.awsRegion }),
    bucket: config.s3Bucket,
    expiresIn: config.imageUrlExpiresIn,
})

if (!config.s3Bucket) {
    console.warn("S3_BUCKET is not set; gallery entries will have imageUrl: null")
}

const app = createApp({ config, userRepository, galleryRepository, imageUrls })

app.listen(config.port, () => {
    console.log(`API listening on http://localhost:${config.port}`)
})
