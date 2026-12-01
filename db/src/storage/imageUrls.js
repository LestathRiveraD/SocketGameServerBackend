// Presigned GET URLs for drawings in the private S3 bucket (S3_BUCKET), valid 1 hour by default.

import { GetObjectCommand } from "@aws-sdk/client-s3"
import { getSignedUrl } from "@aws-sdk/s3-request-presigner"

/** @param {{ client: import("@aws-sdk/client-s3").S3Client, bucket: string | null, expiresIn: number }} deps */
export function createImageUrlSigner({ client, bucket, expiresIn }) {
    return {
        /** @returns {Promise<string | null>} null when there is no bucket or no key */
        async sign(imageKey) {
            if (!bucket || !imageKey) return null
            return getSignedUrl(client, new GetObjectCommand({ Bucket: bucket, Key: imageKey }), { expiresIn })
        },
    }
}
