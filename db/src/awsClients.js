// The AWS SDK side of awsCredentials.js: builds the clients for a set of keys and checks them.

import { DynamoDBClient } from "@aws-sdk/client-dynamodb"
import { DynamoDBDocumentClient, GetCommand } from "@aws-sdk/lib-dynamodb"
import { S3Client } from "@aws-sdk/client-s3"

/** creds = null: the SDK's default chain (AWS_ACCESS_KEY_ID etc. from the environment). */
export function awsClientBuilder(config) {
    return (creds) => {
        const options = { region: config.awsRegion }
        if (creds) {
            options.credentials = {
                accessKeyId: creds.accessKeyId,
                secretAccessKey: creds.secretAccessKey,
                ...(creds.sessionToken ? { sessionToken: creds.sessionToken } : {}),
            }
        }
        const dynamo = new DynamoDBClient(options)
        const doc = DynamoDBDocumentClient.from(dynamo, { marshallOptions: { removeUndefinedValues: true } })
        return { doc, s3: new S3Client(options) }
    }
}

/** The same call login makes (GetItem on the users table), with a key no user can have. */
export function awsClientVerifier(config) {
    return async ({ doc }) => {
        await doc.send(new GetCommand({ TableName: config.usersTable, Key: { username: "__credential_check__" } }))
    }
}
