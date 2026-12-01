import { DynamoDBClient } from "@aws-sdk/client-dynamodb"
import { createApp } from "./src/app.js"
import { loadConfig } from "./src/config.js"
import { createDynamoUserRepository } from "./src/repositories/dynamoUserRepository.js"

const config = loadConfig()

const client = new DynamoDBClient({ region: config.awsRegion })
const userRepository = createDynamoUserRepository({ client, tableName: config.usersTable })
const app = createApp({ config, userRepository })

app.listen(config.port, () => {
    console.log(`API listening on http://localhost:${config.port}`)
})
