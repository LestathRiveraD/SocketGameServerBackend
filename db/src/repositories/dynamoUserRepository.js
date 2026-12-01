// sketchmon-users: partition key `username` (lowercased). Item: username, userId, displayName,
// passwordHash, createdAt (spec section 7).

import { randomUUID } from "node:crypto"
import { GetCommand, PutCommand } from "@aws-sdk/lib-dynamodb"
import { UsernameTakenError } from "../errors.js"

/** @param {{ doc: import("@aws-sdk/lib-dynamodb").DynamoDBDocumentClient, tableName: string }} deps */
export function createDynamoUserRepository({ doc, tableName }) {
    return {
        async getByUsername(username) {
            const res = await doc.send(new GetCommand({ TableName: tableName, Key: { username: username.toLowerCase() } }))
            return res.Item ?? null
        },

        /** Conditional put: an existing username is never overwritten. */
        async create({ username, passwordHash }) {
            const item = {
                username: username.toLowerCase(),
                userId: `u_${randomUUID()}`,
                displayName: username,
                passwordHash,
                createdAt: new Date().toISOString(),
            }
            try {
                await doc.send(
                    new PutCommand({
                        TableName: tableName,
                        Item: item,
                        ConditionExpression: "attribute_not_exists(username)",
                    }),
                )
            } catch (err) {
                if (err?.name === "ConditionalCheckFailedException") throw new UsernameTakenError()
                throw err
            }
            return item
        },
    }
}
