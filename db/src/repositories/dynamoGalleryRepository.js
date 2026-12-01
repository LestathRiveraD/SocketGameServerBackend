// sketchmon-creatures: partition key ownerId, sort key sk = `${createdAt}#${creatureId}`, so a
// Query with ScanIndexForward=false returns a player's creatures newest first. The game server
// writes these items at Results; this service only reads them.

import { QueryCommand } from "@aws-sdk/lib-dynamodb"
import { statsFrom, toGalleryCreature } from "./galleryItems.js"

/** @param {{ doc: import("@aws-sdk/lib-dynamodb").DynamoDBDocumentClient, tableName: string }} deps */
export function createDynamoGalleryRepository({ doc, tableName }) {
    async function queryAll(params) {
        const items = []
        let ExclusiveStartKey
        do {
            const res = await doc.send(new QueryCommand({ ...params, ExclusiveStartKey }))
            items.push(...(res.Items ?? []))
            ExclusiveStartKey = res.LastEvaluatedKey
        } while (ExclusiveStartKey)
        return items
    }

    return {
        async listByOwner(userId, { type } = {}) {
            const params = {
                TableName: tableName,
                KeyConditionExpression: "ownerId = :o",
                ExpressionAttributeValues: { ":o": userId },
                ScanIndexForward: false,
            }
            if (type) {
                params.FilterExpression = "#t = :t"
                params.ExpressionAttributeNames = { "#t": "type" } // `type` is a reserved word
                params.ExpressionAttributeValues[":t"] = type
            }
            return (await queryAll(params)).map(toGalleryCreature)
        },

        async stats(userId) {
            const items = await queryAll({
                TableName: tableName,
                KeyConditionExpression: "ownerId = :o",
                ExpressionAttributeValues: { ":o": userId },
                ProjectionExpression: "matchId, ownerWon",
            })
            return statsFrom(items)
        },
    }
}
