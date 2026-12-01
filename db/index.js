import { DynamoDBClient } from "@aws-sdk/client-dynamodb"
import { DynamoDBDocumentClient } from "@aws-sdk/lib-dynamodb"
import { S3Client } from "@aws-sdk/client-s3"
import { createApp } from "./src/app.js"
import { loadConfig } from "./src/config.js"
import { createDynamoUserRepository } from "./src/repositories/dynamoUserRepository.js"
import { createDynamoGalleryRepository } from "./src/repositories/dynamoGalleryRepository.js"
import { createImageUrlSigner } from "./src/storage/imageUrls.js"

const config = loadConfig()

const client = new DynamoDBClient({ region: config.awsRegion })
const doc = DynamoDBDocumentClient.from(client)
const userRepository = createDynamoUserRepository({ client, tableName: config.usersTable })
const galleryRepository = createDynamoGalleryRepository({ doc, tableName: config.creaturesTable })
const imageUrls = createImageUrlSigner({
    client: new S3Client({ region: config.awsRegion }),
    bucket: config.imagesBucket,
    expiresIn: config.imageUrlExpiresIn,
})

if (!config.imagesBucket) {
    console.warn("IMAGES_BUCKET is not set; gallery entries will have imageUrl: null")
}

const app = createApp({ config, userRepository, galleryRepository, imageUrls })

app.listen(config.port, () => {
    console.log(`API listening on http://localhost:${config.port}`)
})
