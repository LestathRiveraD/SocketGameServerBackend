// The DynamoDB repositories against a fake document client that records commands.

import assert from "node:assert/strict"
import { describe, test } from "node:test"
import { createDynamoGalleryRepository } from "../src/repositories/dynamoGalleryRepository.js"
import { createDynamoUserRepository } from "../src/repositories/dynamoUserRepository.js"
import { UsernameTakenError } from "../src/errors.js"
import { creatureItem } from "./helpers.js"

function fakeDoc(handler) {
    const sent = []
    return {
        sent,
        async send(cmd) {
            sent.push({ name: cmd.constructor.name, input: cmd.input })
            return handler(cmd.constructor.name, cmd.input, sent.length)
        },
    }
}

describe("dynamoUserRepository", () => {
    test("create is a conditional put with a lowercased key", async () => {
        const doc = fakeDoc(() => ({}))
        const repo = createDynamoUserRepository({ doc, tableName: "sketchmon-users" })
        const item = await repo.create({ username: "Ada", passwordHash: "h" })
        const { name, input } = doc.sent[0]
        assert.equal(name, "PutCommand")
        assert.equal(input.TableName, "sketchmon-users")
        assert.equal(input.ConditionExpression, "attribute_not_exists(username)")
        assert.equal(input.Item.username, "ada")
        assert.equal(input.Item.displayName, "Ada")
        assert.equal(item.userId, input.Item.userId)
    })

    test("a taken username becomes UsernameTakenError", async () => {
        const doc = fakeDoc(() => {
            throw Object.assign(new Error("exists"), { name: "ConditionalCheckFailedException" })
        })
        const repo = createDynamoUserRepository({ doc, tableName: "t" })
        await assert.rejects(repo.create({ username: "Ada", passwordHash: "h" }), UsernameTakenError)
    })

    test("getByUsername looks up the lowercased key", async () => {
        const doc = fakeDoc(() => ({ Item: { username: "ada" } }))
        const repo = createDynamoUserRepository({ doc, tableName: "t" })
        assert.deepEqual(await repo.getByUsername("ADA"), { username: "ada" })
        assert.deepEqual(doc.sent[0].input.Key, { username: "ada" })
    })
})

describe("dynamoGalleryRepository", () => {
    test("queries newest first, follows pages and filters by type", async () => {
        const doc = fakeDoc((_name, _input, n) =>
            n === 1
                ? { Items: [creatureItem({ creatureId: "a" })], LastEvaluatedKey: { ownerId: "u", sk: "x" } }
                : { Items: [creatureItem({ creatureId: "b" })] },
        )
        const repo = createDynamoGalleryRepository({ doc, tableName: "sketchmon-creatures" })
        const items = await repo.listByOwner("u_owner", { type: "rock" })
        assert.deepEqual(items.map((i) => i.creatureId), ["a", "b"])
        const first = doc.sent[0].input
        assert.equal(first.ScanIndexForward, false)
        assert.equal(first.KeyConditionExpression, "ownerId = :o")
        assert.equal(first.FilterExpression, "#t = :t")
        assert.deepEqual(first.ExpressionAttributeNames, { "#t": "type" })
        assert.deepEqual(doc.sent[1].input.ExclusiveStartKey, { ownerId: "u", sk: "x" })
        assert.equal(items[0].imageKey, "drawings/m1/a.webp")
    })

    test("stats from a projected query", async () => {
        const doc = fakeDoc(() => ({
            Items: [
                { matchId: "m1", ownerWon: true },
                { matchId: "m1", ownerWon: true },
                { matchId: "m2", ownerWon: false },
            ],
        }))
        const repo = createDynamoGalleryRepository({ doc, tableName: "t" })
        assert.deepEqual(await repo.stats("u"), { matches: 2, wins: 1, creatures: 3 })
        assert.equal(doc.sent[0].input.ProjectionExpression, "matchId, ownerWon")
    })
})
