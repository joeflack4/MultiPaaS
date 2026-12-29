import { createHash, createHmac } from 'node:crypto'
import type { Server } from 'node:http'
import { createServer, type AddressInfo } from 'node:net'
import type { Call } from 'multipaas'

export const PASS_KEY = 'test-pass-key-that-is-not-a-secret-000001'
export const APP_KEY = 'test-app-key-that-is-not-a-secret-0000001'

const part = (value: unknown): string => Buffer.from(JSON.stringify(value)).toString('base64url')

interface Signed extends Call {
  authorization: string
  body: Buffer<ArrayBuffer>
}

/** A call as the service would send it, for tools.handle. */
export function call(
  tool: string,
  args: unknown,
  { claims = {}, header = { alg: 'HS256', typ: 'JWT' }, sent = JSON.stringify({ arguments: args }) }: { claims?: object; header?: object; sent?: string } = {},
): Signed {
  const body = Buffer.from(sent)
  const pass = { iss: 'agent-service', aud: 'shop', exp: Date.now() / 1000 + 60, org: 'org1', sub: 'user1', run: 'run1', tool, key: 'key1',
    body_sha256: createHash('sha256').update(body).digest('hex'), ...claims }
  const unsigned = `${part(header)}.${part(pass)}`
  const signature = createHmac('sha256', PASS_KEY).update(unsigned).digest('base64url')
  return { tool, authorization: `Bearer ${unsigned}.${signature}`, body }
}

const portOf = (server: { address(): AddressInfo | string | null }): number => (server.address() as AddressInfo).port

export const freePort = (): Promise<number> => new Promise((resolve) => {
  const server = createServer().listen(0, '127.0.0.1', () => {
    const port = portOf(server)
    server.close(() => resolve(port))
  })
})

export const listening = (server: Server): Promise<string> =>
  new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(`http://127.0.0.1:${portOf(server)}`)))
