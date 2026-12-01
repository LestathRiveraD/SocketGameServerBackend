// Turns common AWS SDK errors into a one-line explanation of what to fix.

export function explainAwsError(err) {
    const name = err?.name ?? ""
    const message = err?.message ?? String(err)
    const has = (s) => name.includes(s) || message.includes(s)
    if (has("CredentialsProviderError") || has("Could not load credentials")) {
        return "No AWS credentials found. Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY (and AWS_SESSION_TOKEN for temporary ASIA... keys) in .env."
    }
    if (has("ExpiredToken") || has("expired")) {
        return "The temporary AWS credentials expired. Copy fresh AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and AWS_SESSION_TOKEN (e.g. AWS Academy: AWS Details -> AWS CLI) into .env."
    }
    if (has("UnrecognizedClient") || has("InvalidClientTokenId") || has("security token included in the request is invalid") || has("InvalidAccessKeyId")) {
        return "AWS doesn't recognise these keys. Check AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY; temporary keys (starting ASIA) also need AWS_SESSION_TOKEN from the same session."
    }
    if (has("SignatureDoesNotMatch")) {
        return "AWS_SECRET_ACCESS_KEY doesn't match AWS_ACCESS_KEY_ID (copy both again, with no spaces or quotes)."
    }
    if (has("AccessDenied") || has("not authorized")) {
        return `These credentials aren't allowed to do this in ${process.env.AWS_REGION || "this region"}. Use credentials with the needed permission, and check the region is allowed for your account (AWS Academy Learner Lab only allows us-east-1 and us-west-2).`
    }
    if (has("ENOTFOUND") || has("EAI_AGAIN") || has("ECONNREFUSED") || has("ETIMEDOUT")) {
        return "Can't reach AWS. Check the internet connection, any proxy/VPN, and AWS_REGION."
    }
    if (has("ResourceNotFound") || has("NoSuchBucket") || has("NotFound")) {
        return "The table or bucket doesn't exist in this region (check AWS_REGION and the names in .env)."
    }
    return null
}

/** For scripts: print the error with a hint and exit 1. */
export function failWith(err) {
    const hint = explainAwsError(err)
    console.error(err?.name === "ConfigError" ? `error: ${err.message}\nFill these in .env (repo root) or db/.env.` : `error: ${err?.name ?? "Error"}: ${err?.message ?? err}`)
    if (hint) console.error(`hint:  ${hint}`)
    process.exit(1)
}
