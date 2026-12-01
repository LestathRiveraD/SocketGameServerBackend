// npm run db:create-tables  ->  creates any of the 3 tables that don't exist yet (on-demand).
// Needs an IAM identity allowed to dynamodb:CreateTable/DescribeTable (an admin, not sketchmon-server).

import { CreateTableCommand, DescribeTableCommand, DynamoDBClient, waitUntilTableExists } from "@aws-sdk/client-dynamodb"
import { loadConfig } from "../src/config.js"
import { tableDefinitions } from "./tables.js"

const config = loadConfig()
const client = new DynamoDBClient({ region: config.awsRegion })

for (const def of tableDefinitions(config)) {
    try {
        await client.send(new DescribeTableCommand({ TableName: def.TableName }))
        console.log(`exists   ${def.TableName}`)
        continue
    } catch (err) {
        if (err?.name !== "ResourceNotFoundException") throw err
    }
    await client.send(new CreateTableCommand(def))
    await waitUntilTableExists({ client, maxWaitTime: 120 }, { TableName: def.TableName })
    console.log(`created  ${def.TableName}`)
}
client.destroy()
