/** Asks the MultiPaaS service. For the app's server only: never put the app key in a browser. */
import { ConflictError, InvalidError, KeyError, NoAnswerError, NotFoundError, ServiceError, TooManyError } from './errors.js'
import { Help, NO_ORG, type Received, type Sending } from './help.js'
import { isObject } from './json.js'
import { toRun, type Run, type ToolModes } from './run.js'
import { toAlertCheck, toDashboardLink, type AlertCheck, type DashboardLink } from './service.js'

export interface ClientOptions {
  /** The service's address: https, or http on this computer. */
  url: string
  /** The service's AGENTS_APP_KEY. */
  appKey: string
  /** How long to wait for an answer, on top of `wait`. 15000 by default. */
  timeoutMs?: number | undefined
}

/** An earlier message of the conversation. The app keeps those. */
export interface Turn {
  role: 'user' | 'assistant'
  content: string
}

export interface Waiting {
  /** Seconds to wait for the run to end or need a person, up to 120. */
  wait?: number | undefined
}

export interface StartOptions extends Waiting {
  /** Made by the app. The same one again gives the same run, and starts nothing. */
  requestId: string
  /** The agent's name in the agents file. */
  agent: string
  /** Who asks. The app has checked this. */
  userId: string
  message: string
  /** The earlier messages, oldest first, ending with the assistant. */
  history?: readonly Turn[] | undefined
  /** Stricter modes for this run only. A name that isn't one of the agent's tools is an InvalidError. */
  tools?: ToolModes | undefined
}

export interface DecideOptions extends Waiting {
  /** From `run.approval.id`, so that a decision can't land on another question. */
  approvalId: string
  approve: boolean
  /** Who decided. The app has checked that they may. */
  by: string
}

export interface StopOptions extends Waiting {
  /** Who stopped it. */
  by: string
}

/** Whose runs to delete: one user's, or all of the company's. */
export type DeleteOptions = { userId: string; all?: undefined } | { all: true; userId?: undefined }

export interface DashboardPerson {
  /** The same for the same person each time. The app has checked who they are, and that they're the client's own staff. */
  userId: string
  /** An operator may also act, and read text. The service can be set to allow only viewers. */
  role: 'viewer' | 'operator'
}

const ERRORS: Record<number, typeof ServiceError> = { 401: KeyError, 404: NotFoundError, 409: ConflictError, 422: InvalidError, 429: TooManyError }
const AGAIN: readonly (number | undefined)[] = [502, 503, 504]
const LOCAL = ['localhost', '127.0.0.1', '[::1]']
const ORG = /^[A-Za-z0-9_.:@-]{1,120}$/
const RUN_ID = /^[0-9a-f]{32}$/

function baseAddress(url: string): string {
  const parts = URL.parse(url)
  if (!parts) throw new TypeError('url is not an address')
  if (parts.protocol !== 'https:' && !(parts.protocol === 'http:' && LOCAL.includes(parts.hostname))) {
    throw new TypeError('url needs https, except on this computer')
  }
  if (parts.username || parts.password || parts.search || parts.hash) throw new TypeError('url needs to be a plain address')
  return parts.origin + parts.pathname.replace(/\/+$/, '')
}

/** Such as ECONNREFUSED or TimeoutError. Never the whole message, which could repeat what was sent. */
function kindOf(error: unknown): string {
  if (!(error instanceof Error)) return 'unknown'
  const code = isObject(error.cause) ? error.cause['code'] : undefined
  return typeof code === 'string' ? code : error.name
}

/**
 * Starts runs, follows them, and approves, stops or deletes them. Make one for the whole app, on its server.
 *
 * The first argument of each method for runs is the company (`org`) that the user belongs to. Take it from your own sign-in, never from the browser.
 * What goes wrong is a {@link ServiceError}, or a TypeError if the call itself is wrong.
 *
 * @example
 * ```ts
 * import { Client } from 'multipaas'
 *
 * const client = new Client({ url: process.env.AGENTS_URL!, appKey: process.env.AGENTS_APP_KEY! })
 *
 * const run = await client.start(org, { requestId, agent: 'support', userId, message: 'Order 1001 arrived broken', wait: 20 })
 * if (run.status === 'waiting_for_approval') console.log(run.approval.title, run.approval.arguments)
 * if (run.status === 'done') console.log(run.answer)
 * ```
 */
export class Client {
  /** The service's address, without a slash at the end. */
  readonly url: string
  /** The help assistant, for an app that shows it. */
  readonly help: Help
  readonly #appKey: string
  readonly #timeoutMs: number

  constructor({ url, appKey, timeoutMs = 15_000 }: ClientOptions) {
    // Checked here, because fetch puts a header that it can't send into its error message
    if (typeof appKey !== 'string' || !/^[\x21-\x7e]+$/.test(appKey)) throw new TypeError('appKey is missing, or has characters such as spaces')
    this.url = baseAddress(url)
    this.#appKey = appKey
    this.#timeoutMs = timeoutMs
    this.help = new Help((sending) => this.#fetch(sending), (status, text) => this.#read(status, text))
  }

  /**
   * Starts a run. If no answer comes, it's tried once more with the same requestId, which can't start a second run.
   *
   * @example
   * ```ts
   * const run = await client.start(org, {
   *   requestId: message.id, // Yours, and kept: the same one gives the same run
   *   agent: 'support',
   *   userId,
   *   message: message.text,
   *   tools: { refund_order: 'off' }, // Stricter, for this run only
   *   wait: 20,
   * })
   * ```
   */
  async start(org: string, { requestId, agent, userId, message, history, tools, wait }: StartOptions): Promise<Run> {
    const body = { request_id: requestId, agent, user_id: userId, message, history, tools }
    const send = () => this.#send(org, 'POST', '/v1/runs', { body, wait })
    try {
      return toRun(await send())
    } catch (error) {
      const again = error instanceof NoAnswerError || (error instanceof ServiceError && AGAIN.includes(error.status))
      if (!again || !requestId) throw error
      await new Promise((resolve) => setTimeout(resolve, 500))
      return toRun(await send())
    }
  }

  /**
   * The run as it is now. With `wait`, the answer comes as soon as the run ends or needs a person.
   *
   * @example
   * ```ts
   * let run = await client.get(org, id)
   * while (run.status === 'running') run = await client.get(org, id, { wait: 30 })
   * ```
   */
  async get(org: string, id: string, { wait }: Waiting = {}): Promise<Run> {
    return toRun(await this.#send(org, 'GET', this.#run(id), { wait }))
  }

  /** The company's latest runs, the newest first. `limit` is at most 100. */
  async recent(org: string, { limit }: { limit?: number | undefined } = {}): Promise<Run[]> {
    const sent = await this.#send(org, 'GET', '/v1/runs', { query: { limit } })
    if (!Array.isArray(sent)) throw new ServiceError('The service sent something unexpected', 200)
    return sent.map((one: unknown) => toRun(one))
  }

  /**
   * Approves or refuses what waits. Check first that this person may decide.
   *
   * It isn't tried again by itself. After a {@link NoAnswerError}, get the run to see whether the decision arrived.
   *
   * @example
   * ```ts
   * if (run.status === 'waiting_for_approval') {
   *   run = await client.decide(org, run.id, { approvalId: run.approval.id, approve: true, by: userId, wait: 20 })
   * }
   * ```
   */
  async decide(org: string, id: string, { approvalId, approve, by, wait }: DecideOptions): Promise<Run> {
    // The service would take "yes" or 1 as true. Only a real true approves here
    if (typeof approve !== 'boolean') throw new TypeError('approve has to be true or false')
    return toRun(await this.#send(org, 'POST', `${this.#run(id)}/decision`, { body: { approval_id: approvalId, approve, by }, wait }))
  }

  /** Stops a run. One that has ended stays as it is. A change that is already on its way to your app may still happen. */
  async stop(org: string, id: string, { by, wait }: StopOptions): Promise<Run> {
    return toRun(await this.#send(org, 'POST', `${this.#run(id)}/stop`, { body: { by }, wait }))
  }

  /**
   * Deletes the text of one user's runs, or of all the company's. **It can't be undone.** Gives how many runs had text. Runs that work or wait
   * are stopped first. It isn't tried again by itself, but after a {@link NoAnswerError} it's safe to ask again.
   *
   * @example
   * ```ts
   * await client.deleteRuns(org, { userId }) // This user's
   * await client.deleteRuns(org, { all: true }) // All of the company's
   * ```
   */
  async deleteRuns(org: string, { userId, all }: DeleteOptions): Promise<number> {
    // A user id that is missing by mistake mustn't delete everybody's
    const one = userId !== undefined && userId !== null
    if (one ? all !== undefined : all !== true) throw new TypeError('Give either userId or all: true')
    const sent = await this.#send(org, 'POST', '/v1/runs/delete', { body: one ? { user_id: userId } : { all } })
    if (!isObject(sent) || typeof sent['deleted'] !== 'number') throw new ServiceError('The service sent something unexpected (deleted)', 200)
    return sent['deleted']
  }

  /**
   * Lets one person into the service's dashboard, without a second sign-in. They see the runs of every company, so it's **only for the
   * client's own staff:** check that first. Send their browser to `url` at once. It works one time, so don't log it.
   */
  async dashboardLink({ userId, role }: DashboardPerson): Promise<DashboardLink> {
    return toDashboardLink(await this.#send(NO_ORG, 'POST', '/v1/dashboard-links', { body: { user_id: userId, role } }))
  }

  /** Looks for alerts now, and sends the new ones. For a service that sleeps: call it on a schedule. */
  async checkAlerts(): Promise<AlertCheck> {
    return toAlertCheck(await this.#send(NO_ORG, 'POST', '/v1/alerts/check'))
  }

  #run(id: string): string {
    // Only the service's own ids, so that an id from a browser can't point the request elsewhere
    if (typeof id !== 'string' || !RUN_ID.test(id)) throw new NotFoundError('No such run', 404)
    return `/v1/runs/${id}`
  }

  async #send(org: string | typeof NO_ORG, method: string, path: string, more: Omit<Sending, 'org' | 'method' | 'path'> = {}): Promise<unknown> {
    const { status, body } = await this.#fetch({ org, method, path, ...more })
    return this.#read(status, new TextDecoder().decode(body))
  }

  async #fetch({ org, method, path, body, wait, query = {}, user, timeoutMs = this.#timeoutMs }: Sending): Promise<Received> {
    // The type check matters: a missing company would otherwise be sent as "undefined"
    if (org !== NO_ORG && (typeof org !== 'string' || !ORG.test(org))) throw new TypeError('org has characters that the service does not take, or is too long')
    const address = new URL(this.url + path)
    for (const [name, value] of Object.entries({ ...query, wait })) if (value !== undefined) address.searchParams.set(name, String(value))
    const sending = body && JSON.stringify(body)
    try {
      const response = await fetch(address, {
        method,
        redirect: 'manual', // The key goes to this address only
        signal: AbortSignal.timeout(Math.ceil((wait ?? 0) * 1000 + timeoutMs)),
        headers: {
          authorization: `Bearer ${this.#appKey}`, ...(org !== NO_ORG && { 'x-org-id': org }), ...(user !== undefined && { 'x-user-id': user }),
          ...(body && { 'content-type': 'application/json' }),
        },
        ...(sending !== undefined && { body: sending }),
      })
      return { status: response.status, headers: response.headers, body: new Uint8Array(await response.arrayBuffer()) }
    } catch (error) {
      throw new NoAnswerError(`No answer from ${this.url} (${kindOf(error)})`)
    }
  }

  #read(status: number, text: string): unknown {
    let sent: unknown
    try {
      sent = JSON.parse(text)
    } catch {
      sent = undefined
    }
    if (status === 200 && typeof sent === 'object' && sent !== null) return sent
    const { error, fields } = isObject(sent) ? sent : {}
    const why = typeof error === 'string' ? error : 'The service did not answer as expected'
    const Kind = ERRORS[status] ?? ServiceError
    throw new Kind(`${status}: ${why}`, status, Array.isArray(fields) ? fields.map(String) : undefined)
  }
}
