import { DynamoDBClient, ListTablesCommand, } from "@aws-sdk/client-dynamodb";

const client = new DynamoDBClient({
    region: process.env.AWS_REGION ?? "us-west-2",
})

async function main() {
    try {
        const response = await client.send(
            new ListTablesCommand({})
        )
        console.log("Sucessfully connected to DynamoDB.")
        console.log("Tables:", response.TableNames)
    } catch (error) {
        console.error("DynamoDB connection failed: ", error.message)
        process.exitCode = 1
    } finally {
        client.destroy()
    }
}

main()
