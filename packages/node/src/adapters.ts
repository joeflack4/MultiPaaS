/** Small adapters from web frameworks to tools.handle. Each reads the body as it arrived. */
import { MAX_BYTES, type Tools } from './tools.js'

/**
 * For Express: app.post('/agent-tools/:tool', express.raw({ type: '*\/*', limit: '64kb' }), expressHandler(tools))
 * Put it before express.json().
 */
export function expressHandler<Tx>(tools: Tools<Tx>) {
  return async (req: any, res: any): Promise<void> => {
    if (!Buffer.isBuffer(req.body)) {
      console.error('multipaas: the body is missing. Use express.raw() on this route, before any express.json()')
      return void res.status(500).json({ error: 'Something went wrong in the app' })
    }
    const { status, answer } = await tools.handle({ tool: req.params.tool, authorization: req.headers.authorization, body: req.body })
    res.status(status).json(answer)
  }
}

/** For anything with the standard Request and Response. The tool's name is the last part of the address. */
export function fetchHandler<Tx>(tools: Tools<Tx>) {
  return async (request: Request): Promise<Response> => {
    if (request.method !== 'POST') return Response.json({ error: 'Use POST' }, { status: 405 })
    const body = await readBody(request)
    if (!body) return Response.json({ error: 'Too long' }, { status: 413 })
    const tool = new URL(request.url).pathname.split('/').pop()!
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
