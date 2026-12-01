// Every error response is { error: "<message>" }, the shape the web client reads.

export class HttpError extends Error {
    /** @param {number} status @param {string} message */
    constructor(status, message) {
        super(message)
        this.status = status
    }
}

export class UsernameTakenError extends Error {
    constructor() {
        super("That username is taken.")
    }
}
