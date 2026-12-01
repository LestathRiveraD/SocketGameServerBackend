// npm run db:create-tables  ->  creates any of the 3 tables that don't exist yet (on-demand).
// Needs credentials allowed to dynamodb:CreateTable/DescribeTable (an admin or lab role,
// not the least-privilege sketchmon-server user).

import "../src/env.js"
import { CreateTableCommand, DescribeTableCommand, DynamoDBClient, waitUntilTableExists } from "@aws-sdk/client-dynamodb"
import { failWith } from "../src/awsErrors.js"
import { loadConfig } from "../src/config.js"
import { describeCredentials } from "../src/awsInfo.js"
import { tableDefinitions } from "./tables.js"

let client
try {
    const config = loadConfig()
    console.log(describeCredentials(config))
    client = new DynamoDBClient({ region: config.awsRegion })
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
} catch (err) {
    failWith(err)
} finally {
    client?.destroy()
}
