/** Checks the pass that comes with each tool call, as docs/api.md says. */
import { createHash, createHmac, timingSafeEqual, type KeyObject } from 'node:crypto'

export interface Pass {
  org: string
  sub: string
  run: string
  key: string
}

const TOKEN = /^Bearer ([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)$/
const MAX_HEADER = 8192

function read(part: string): Record<string, unknown> {
  const value: unknown = JSON.parse(Buffer.from(part, 'base64url').toString())
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('not an object')
  return value as Record<string, unknown>
}

const text = (value: unknown): value is string => typeof value === 'string' && value !== ''

/** The pass, or null if anything about it is wrong. `client` is this app's name and `tool` the one that was called. */
export function readPass(secret: KeyObject, client: string, tool: string, header: unknown, body: Uint8Array): Pass | null {
  if (typeof header !== 'string' || header.length > MAX_HEADER) return null
  const [, head, payload, signature] = TOKEN.exec(header) ?? []
  if (!head || !payload || !signature) return null
  const right = Buffer.from(createHmac('sha256', secret).update(`${head}.${payload}`).digest('base64url'))
  const given = Buffer.from(signature)
  if (given.length !== right.length || !timingSafeEqual(given, right)) return null
  try {
    const top = read(head)
    if (top.alg !== 'HS256' || 'crit' in top) return null
    const { iss, aud, exp, org, sub, run, key, tool: named, body_sha256 } = read(payload)
    if (iss !== 'agent-service' || aud !== client) return null
    if (typeof exp !== 'number' || !(Date.now() / 1000 < exp)) return null // No leeway
    if (named !== tool || body_sha256 !== createHash('sha256').update(body).digest('hex')) return null
    return text(org) && text(sub) && text(run) && text(key) ? { org, sub, run, key } : null
  } catch {
    return null
  }
}
