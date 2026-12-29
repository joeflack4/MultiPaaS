/** Small adapters from web frameworks to tools.handle. Each reads the body as it arrived. */
import { MAX_BYTES, type Tools } from './tools.js'

/** The part of {@link Tools} that an adapter needs, so that any Tools fit. */
export type Handles = Pick<Tools, 'handle'>

/** What expressHandler reads from Express's request. `express.raw()` puts the body there. */
export interface ExpressRequest {
  readonly params: { readonly tool: string }
  readonly headers: { readonly authorization?: string | undefined }
  readonly body?: unknown
}

/** What expressHandler uses of Express's response. */
export interface ExpressResponse {
  status(code: number): { json(body: unknown): unknown }
}

/**
 * For Express. Put this route before any `express.json()`, because the body has to be read as it arrived, and name the parameter `tool`.
 *
 * @example
 * ```ts
 * app.post('/agent-tools/:tool', express.raw({ type: () => true, limit: '64kb' }), expressHandler(tools))
 * ```
 */
export function expressHandler(tools: Handles): (req: ExpressRequest, res: ExpressResponse) => Promise<void> {
  return async (req, res) => {
    if (!Buffer.isBuffer(req.body)) {
      console.error('multipaas: the body is missing. Use express.raw() on this route, before any express.json()')
      res.status(500).json({ error: 'Something went wrong in the app' })
      return
    }
    const { status, answer } = await tools.handle({ tool: req.params.tool, authorization: req.headers.authorization, body: req.body })
    res.status(status).json(answer)
  }
}

/**
 * For anything with the standard Request and Response, such as Next.js or Hono. The tool's name is the last part of the address.
 *
 * @example
 * ```ts
 * // Next.js: app/agent-tools/[tool]/route.ts
 * export const POST = fetchHandler(tools)
 *
 * // Hono
 * app.post('/agent-tools/:tool', (c) => fetchHandler(tools)(c.req.raw))
 * ```
 */
export function fetchHandler(tools: Handles): (request: Request) => Promise<Response> {
  return async (request) => {
    if (request.method !== 'POST') return Response.json({ error: 'Use POST' }, { status: 405 })
    const body = await readBody(request)
    if (!body) return Response.json({ error: 'Too long' }, { status: 413 })
    const tool = new URL(request.url).pathname.split('/').pop() ?? ''
    const { status, answer } = await tools.handle({ tool, authorization: request.headers.get('authorization'), body })
    return Response.json(answer, { status })
  }
}

/** The body, or null if it's too long. Stops reading there. */
async function readBody(request: Request): Promise<Uint8Array | null> {
  const parts: Uint8Array[] = []
  let size = 0
  for await (const part of request.body ?? []) {
    if ((size += part.length) > MAX_BYTES) return null
    parts.push(part)
  }
  return Buffer.concat(parts)
}
