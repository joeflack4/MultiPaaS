import { createHash, createHmac } from 'node:crypto'
import { createServer } from 'node:net'

export const PASS_KEY = 'test-pass-key-that-is-not-a-secret-000001'
export const APP_KEY = 'test-app-key-that-is-not-a-secret-0000001'

const part = (value) => Buffer.from(JSON.stringify(value)).toString('base64url')

/** A call as the service would send it, for tools.handle. */
export function call(tool, args, { claims = {}, header = { alg: 'HS256', typ: 'JWT' }, sent = JSON.stringify({ arguments: args }) } = {}) {
  const body = Buffer.from(sent)
  const pass = { iss: 'agent-service', aud: 'shop', exp: Date.now() / 1000 + 60, org: 'org1', sub: 'user1', run: 'run1', tool, key: 'key1',
    body_sha256: createHash('sha256').update(body).digest('hex'), ...claims }
  const unsigned = `${part(header)}.${part(pass)}`
  const signature = createHmac('sha256', PASS_KEY).update(unsigned).digest('base64url')
  return { tool, authorization: `Bearer ${unsigned}.${signature}`, body }
}

export const freePort = () => new Promise((resolve) => {
  const server = createServer().listen(0, '127.0.0.1', () => {
    const { port } = server.address()
    server.close(() => resolve(port))
  })
})

export const listening = (server) => new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(`http://127.0.0.1:${server.address().port}`)))
