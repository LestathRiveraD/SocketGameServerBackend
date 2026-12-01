import bcrypt from "bcryptjs"

export const BCRYPT_COST = 10

export const hashPassword = (password) => bcrypt.hash(password, BCRYPT_COST)
export const checkPassword = (password, hash) => bcrypt.compare(password, hash)
