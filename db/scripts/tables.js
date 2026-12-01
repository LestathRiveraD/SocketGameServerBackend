// The 3 DynamoDB tables (spec section 7, issue "AWS setup"). Names come from the env.

export function tableDefinitions(config) {
    return [
        { TableName: config.usersTable, keys: [["username", "HASH"]] },
        { TableName: config.creaturesTable, keys: [["ownerId", "HASH"], ["sk", "RANGE"]] },
        { TableName: config.matchesTable, keys: [["matchId", "HASH"]] },
    ].map(({ TableName, keys }) => ({
        TableName,
        BillingMode: "PAY_PER_REQUEST",
        KeySchema: keys.map(([AttributeName, KeyType]) => ({ AttributeName, KeyType })),
        AttributeDefinitions: keys.map(([AttributeName]) => ({ AttributeName, AttributeType: "S" })),
    }))
}
