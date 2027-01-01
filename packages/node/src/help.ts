/** The help assistant, for an app that shows it: send your documents, and pass on what your users' browsers ask. See docs/help.md. */
import { NoAnswerError, ServiceError } from './errors.js'
import { isObject } from './json.js'

/** Said outright for a request that is for no company, so that a missing `org` is still an error. */
export const NO_ORG: unique symbol = Symbol('no company')

/** One request to the service. Only {@link Client} makes and sends these. */
export interface Sending {
  org: string | typeof NO_ORG
  method: string
  path: string
  body?: object | undefined
  wait?: number | undefined
  query?: Record<string, string | number | undefined>
  /** For the help assistant: who asks. */
  user?: string
  /** Instead of the client's. */
  timeoutMs?: number
}

/** What came back, before anything is made of it. */
export interface Received {
  status: number
  headers: Headers
  body: Uint8Array<ArrayBuffer>
}

/** One page of your documentation. */
export interface HelpPage {
  /** Its name in addresses, such as `Farming`. */
  slug: string
  title: string
  /** Where your app shows it: a path, `#...`, or a whole address. */
  url: string
  markdown: string
  /** The slug of the page above it. */
  parent?: string | undefined
  /** Its place among the others, lowest first. */
  position?: number | undefined
}

/** All of your documentation, for `client.help.sync`. */
export interface HelpPages {
  /** Changes when the pages do, such as a commit or a hash. */
  revision: string
  /** How to link to a heading, such as `{url}#{anchor}`. */
  sectionUrl: string
  /** Where relative images are, such as `/images/{name}`. Without it they are left out. */
  imageUrl?: string | undefined
  pages: readonly HelpPage[]
}

/** Which documents the service has. */
export interface HelpDocs {
  /** Null: there are none yet. */
  revision: string | null
  articles: number
  sections: number
  syncedAt: string | null
  /** Did this `sync` change them? */
  changed: boolean
}

/** One request of a browser to your app's /api/help/..., and who sent it. */
export interface HelpRequest {
  method: string
  /** What follows /api/help in the address, as it arrived: with the query, and still encoded. Such as `/search?q=seeds`. */
  url: string
  /** The body, for a POST. */
  body?: Uint8Array | undefined
  /** The company of who is signed in, from your own sign-in. */
  org: string
  /** Who is signed in, from your own sign-in. */
  user: string
  /** May they draft replies, and see everybody's questions? */
  staff: boolean
  /** What a decision is recorded under. Without it, `user`. */
  name?: string | undefined
}

/** What to answer the browser with. */
export interface HelpAnswer {
  status: number
  headers: Record<string, string>
  body: Uint8Array<ArrayBuffer>
}

const MAX_BODY = 256 * 1024 // As the service takes
const MAX_WAIT = 120
const MAX_SLUG = 200, MAX_WORDS = 2000 // As the service takes
const SYNC_MS = 120_000 // The service reads and indexes all pages before it answers
const ID = /^[A-Za-z0-9_.:@-]{1,120}$/
const QUESTION = /^[0-9a-f]{32}$/
const SCRIPT = /^[a-z][a-z0-9_-]{0,60}\.js$/
const NAME = /^[^\x00-\x1f\x7f]{1,120}$/
const PASSED_ON = [200, 404, 409, 413, 422, 429] // Any other status is between the app and the service

/** What the browser sent can't be passed on. */
class No extends Error {
  readonly status: number
  constructor(status: number, why: string) {
    super(why)
    this.status = status
  }
}
const notFound = (): No => new No(404, 'Not found')
const wrong = (): No => new No(422, 'Wrong request')

/** These come from the app, so a wrong one is the app's mistake. Without a user, the service would show anybody's question. */
function checkPerson({ org, user, staff, name }: HelpRequest): void {
  if (typeof org !== 'string' || !ID.test(org)) throw new TypeError('org is missing, or has characters that the service does not take')
  if (typeof user !== 'string' || !ID.test(user)) throw new TypeError('user is missing, or has characters that the service does not take')
  if (typeof staff !== 'boolean') throw new TypeError('staff has to be true or false')
  if (name !== undefined && (typeof name !== 'string' || !NAME.test(name))) {
    throw new TypeError('name is empty or too long, or has characters that the service does not take')
  }
}

function readObject(body: Uint8Array | undefined): Record<string, unknown> {
  if (body && body.length > MAX_BODY) throw new No(413, 'Too long')
  let sent: unknown
  try {
    sent = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body))
  } catch {
    throw wrong()
  }
  if (!isObject(sent)) throw wrong()
  return sent
}

function readWait(query: URLSearchParams): number | undefined {
  const sent = query.get('wait')
  if (sent === null) return undefined
  const seconds = sent.trim() ? Number(sent) : NaN
  if (!(seconds >= 0 && seconds <= MAX_WAIT)) throw wrong() // Not for NaN either
  return seconds
}

/** The path, decoded. A page's own slashes are encoded or not, which means the same. */
function readPath(path: string): string {
  try {
    return decodeURIComponent(path)
  } catch {
    throw notFound()
  }
}

const pick = (from: URLSearchParams, ...names: string[]): Record<string, string> =>
  Object.fromEntries(names.flatMap((name) => { const value = from.get(name); return value === null ? [] : [[name, value]] }))

/** The request for the service, or a No. Only what is named here is passed on, and never who the browser says it is. */
function toSending(request: HelpRequest): Sending {
  const { method, url, body, org, user, staff, name = user } = request
  const [path = '', ...rest] = url.split('#', 1)[0]!.split('?')
  const query = new URLSearchParams(rest.join('?'))
  const decoded = readPath(path)
  const parts = decoded.replace(/^\/+|\/+$/g, '').split('/')
  const [first, second, third] = parts
  const to = (more: Partial<Sending> = {}): Sending => ({ org, method, path: `/v1/help/${parts.join('/')}`, ...more })
  const staffOnly = (): void => {
    if (!staff) throw new No(403, 'This is for staff only')
  }

  // Before the slashes at the ends go: they can belong to the page's slug
  const slug = /^\/?articles\/(.+)$/s.exec(decoded)?.[1]
  if (method === 'GET' && slug !== undefined) {
    const pieces = slug.split('/')
    if (slug.length > MAX_SLUG || pieces.includes('.') || pieces.includes('..')) throw notFound() // Dots would lead out of here
    return to({ path: `/v1/help/articles/${pieces.map(encodeURIComponent).join('/')}` })
  }
  if (method === 'GET' && parts.length === 1) {
    if (first === 'config' || first === 'articles') return to()
    if (first === 'search' && (query.get('q') ?? '').length > MAX_WORDS) throw wrong()
    if (first === 'search') return to({ query: pick(query, 'q', 'limit', 'mode') })
    if (first === 'report') {
      staffOnly()
      return to({ query: pick(query, 'days') })
    }
  }
  if (method === 'GET' && first === 'static' && parts.length === 2 && SCRIPT.test(second!)) return to()
  if (method === 'POST' && first === 'questions' && parts.length === 1) {
    const { request_id, question, kind, history } = readObject(body)
    if (kind !== undefined && kind !== 'answer') staffOnly()
    return to({ wait: readWait(query), body: { request_id, question, kind, history, user_id: user } })
  }
  if (first === 'questions' && parts.length <= 3 && QUESTION.test(second ?? '')) {
    if (method === 'GET' && parts.length === 2) return to({ wait: readWait(query), user })
    if (method === 'POST' && third === 'rating') return to({ user, body: { helpful: readObject(body)['helpful'] } })
    if (method === 'POST' && third === 'decision') {
      staffOnly()
      const { decision, text } = readObject(body)
      return to({ body: { decision, text, by: name } })
    }
  }
  if (method === 'POST' && parts.length === 2 && first === 'unanswered' && second === 'close') {
    staffOnly()
    return to({ body: { ids: readObject(body)['ids'], by: name } })
  }
  throw notFound()
}

const said = (status: number, error: string): HelpAnswer => ({
  status,
  headers: { 'content-type': 'application/json', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' },
  body: new TextEncoder().encode(JSON.stringify({ error })),
})

/** Such as a wrong app key. The browser can't do anything about it, and a 401 would tell the user to sign in again. */
function unusable(why: string): HelpAnswer {
  console.error(`multipaas: the help assistant can't be used (${why})`)
  return said(502, "The help assistant can't be reached")
}

function toDocs({ status, body }: Received, read: (status: number, text: string) => unknown): HelpDocs {
  const sent = read(status, new TextDecoder().decode(body))
  const { revision, articles, sections, synced_at: syncedAt, changed = false } = isObject(sent) ? sent : {}
  const isText = (value: unknown): value is string | null => value === null || typeof value === 'string'
  if (!isText(revision) || typeof articles !== 'number' || typeof sections !== 'number' || !isText(syncedAt) || typeof changed !== 'boolean') {
    throw new ServiceError('The service sent something unexpected (documents)', 200)
  }
  return { revision, articles, sections, syncedAt, changed }
}

/**
 * The help assistant of the service, as `client.help`. It's for an app that shows the service's robot and help pages.
 *
 * @example
 * ```ts
 * // When your app starts
 * await client.help.sync({ revision, sectionUrl: '{url}#{anchor}', pages })
 * ```
 */
export class Help {
  readonly #send: (sending: Sending) => Promise<Received>
  readonly #read: (status: number, text: string) => unknown

  /** @internal */
  constructor(send: (sending: Sending) => Promise<Received>, read: (status: number, text: string) => unknown) {
    this.#send = send
    this.#read = read
  }

  /** Which documents the service has. */
  async docs(): Promise<HelpDocs> {
    return toDocs(await this.#send({ org: NO_ORG, method: 'GET', path: '/v1/help/docs' }), this.#read)
  }

  /**
   * Replaces the service's documents with these, unless it has this `revision` already. Call it when your app starts.
   * Pages that aren't in it are removed.
   */
  async sync({ revision, sectionUrl, imageUrl, pages }: HelpPages): Promise<HelpDocs> {
    const now = await this.docs()
    if (now.revision === revision) return now
    const body = { revision, section_url: sectionUrl, image_url: imageUrl, pages }
    return toDocs(await this.#send({ org: NO_ORG, method: 'PUT', path: '/v1/help/docs', body, timeoutMs: SYNC_MS }), this.#read)
  }

  /**
   * Answers one request of a browser to your app's /api/help/... Say who is signed in, from your own sign-in: what the browser says about that
   * isn't used. Only a mistake of your app rejects, such as a missing `user`, and never what a browser sent.
   *
   * @example
   * ```ts
   * app.use('/api/help', express.raw({ type: () => true, limit: '256kb' }), async (req, res) => {
   *   const { org, user, staff } = signedIn(req) // Yours
   *   const body = Buffer.isBuffer(req.body) ? req.body : undefined
   *   const answer = await client.help.handle({ method: req.method, url: req.url, body, org, user, staff })
   *   res.status(answer.status).set(answer.headers).end(answer.body)
   * })
   * ```
   */
  async handle(request: HelpRequest): Promise<HelpAnswer> {
    checkPerson(request)
    try {
      const { status, headers, body } = await this.#send(toSending(request))
      if (!PASSED_ON.includes(status)) return unusable(`the service answered with ${status}`)
      const script = headers.get('content-type')?.startsWith('text/javascript')
      return {
        status,
        headers: {
          'content-type': script ? 'text/javascript; charset=utf-8' : 'application/json',
          'cache-control': headers.get('cache-control') ?? 'no-store',
          'x-content-type-options': 'nosniff',
        },
        body,
      }
    } catch (error) {
      if (error instanceof No) return said(error.status, error.message)
      if (error instanceof NoAnswerError) return unusable(error.message)
      if (error instanceof RangeError) return said(422, 'Wrong request') // Lists in lists, too deep to be written again
      throw error
    }
  }
}
