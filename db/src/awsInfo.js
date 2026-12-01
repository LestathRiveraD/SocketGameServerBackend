// One line saying which credentials and region a script uses (never prints secrets).

export function describeCredentials(config, env = process.env) {
    const id = env.AWS_ACCESS_KEY_ID ?? ""
    const kind = id.startsWith("ASIA")
        ? `temporary keys ${id.slice(0, 4)}…${id.slice(-4)}${env.AWS_SESSION_TOKEN ? " + session token" : " WITHOUT AWS_SESSION_TOKEN"}`
        : id
          ? `keys ${id.slice(0, 4)}…${id.slice(-4)}`
          : "the default AWS credential chain (no AWS_ACCESS_KEY_ID set)"
    return `AWS: ${kind}, region ${config.awsRegion}`
}
