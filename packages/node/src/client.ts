/** Asks the MultiPaaS service. For the app's server only: never put the app key in a browser. */

export interface ClientOptions {
  /** The service's address: https, or http on this computer. */
  url: string
  /** The service's AGENTS_APP_KEY. */
  appKey: string
  /** How long to wait for an answer, on top of `wait`. 15000 by default. */
  timeoutMs?: number
}

export interface Turn {
  role: 'user' | 'assistant'
  content: string
}

/** Stricter modes for one run: tool name to "ask" or "off". It never loosens what the agents file says. */
export type ToolModes = Record<string, 'ask' | 'off'>

export interface Waiting {
  /** Seconds to wait for the run to end or need a person, up to 120. */
  wait?: number
}

export interface StartOptions extends Waiting {
  /** Made by the app. The same one again gives the same run, and starts nothing. */
  requestId: string
  agent: string
  userId: string
  message: string
  /** The earlier messages, oldest first, ending with the assistant. */
  history?: Turn[]
  tools?: ToolModes
}

export interface DecideOptions extends Waiting {
  approvalId: string
  approve: boolean
  /** Who decided. The app has checked that they may. */
  by: string
}

export interface StopOptions extends Waiting {
  by: string
}

export interface Approval {
  id: string
  tool: string
  title: string
  arguments: Record<string, unknown>
  evidence: { check: string; ok: boolean; detail: string }[]
}

export interface Run {
  id: string
  client: string
  orgId: string
  userId: string
  requestId: string
  agent: string
  agentVersion: string
  model: string
  message: string
  status: 'running' | 'waiting_for_approval' | 'done' | 'failed' | 'stopped'
  reason: string | null
  outcome: string | null
  answer: string | null
  confirmed: boolean | null
  refusedClaims: number
  approval: Approval | null
  /** As the service sends them. */
  steps: Record<string, any>[]
  modelCalls: number
  tokensIn: number
  tokensOut: number
  costUsd: number
  createdAt: string
  updatedAt: string
  endedAt: string | null
  /** The stricter modes that were asked for this run. */
  tools: ToolModes
}

/** The service didn't do what was asked. `status` is the HTTP status, if there was an answer. */
export class ServiceError extends Error {
  override name = 'ServiceError'
  readonly status: number | undefined
  /** For a 422: which fields were wrong. */
  readonly fields: string[] | undefined
  constructor(message: string, status?: number, fields?: string[]) {
    super(message)
    this.status = status
    this.fields = fields
  }
}
/** 401: the app key is wrong. */
export class KeyError extends ServiceError {
  override name = 'KeyError'
}
/** 404: no such run or agent for this company. */
export class NotFoundError extends ServiceError {
  override name = 'NotFoundError'
}
/** 409: the requestId was used for another request, or nothing waits for this decision. */
export class ConflictError extends ServiceError {
  override name = 'ConflictError'
}
/** 422: something in the request is wrong. */
export class InvalidError extends ServiceError {
  override name = 'InvalidError'
}
/** 429: too many runs in a minute. */
export class TooManyError extends ServiceError {
  override name = 'TooManyError'
}
/** No answer: nobody knows whether the service got the request. */
export class NoAnswerError extends ServiceError {
  override name = 'NoAnswerError'
}

const ERRORS: Record<number, typeof ServiceError> = { 401: KeyError, 404: NotFoundError, 409: ConflictError, 422: InvalidError, 429: TooManyError }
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

function toRun(sent: any): Run {
  if (typeof sent?.id !== 'string') throw new ServiceError('The service sent something unexpected', 200)
  const { id, client, org_id, user_id, request_id, agent, agent_version, model, message, status, reason, outcome, answer, confirmed,
    refused_claims, approval, steps, model_calls, tokens_in, tokens_out, cost_usd, created_at, updated_at, ended_at,
    tools = {} } = sent // An older service sends no tools
  return { id, client, orgId: org_id, userId: user_id, requestId: request_id, agent, agentVersion: agent_version, model, message, status, reason,
    outcome, answer, confirmed, refusedClaims: refused_claims, approval, steps, modelCalls: model_calls, tokensIn: tokens_in,
    tokensOut: tokens_out, costUsd: cost_usd, createdAt: created_at, updatedAt: updated_at, endedAt: ended_at, tools }
}

interface Sending {
  body?: object
  wait?: number
  query?: Record<string, number | undefined>
}

export class Client {
  readonly url: string
  readonly #appKey: string
  readonly #timeoutMs: number

  constructor({ url, appKey, timeoutMs = 15_000 }: ClientOptions) {
    // Checked here, because fetch puts a header that it can't send into its error message
    if (typeof appKey !== 'string' || !/^[\x21-\x7e]+$/.test(appKey)) throw new TypeError('appKey is missing, or has characters such as spaces')
    this.url = baseAddress(url)
    this.#appKey = appKey
    this.#timeoutMs = timeoutMs
  }

  /** Starts a run. If no answer comes, it's tried once more with the same requestId, which can't start a second run. */
  async start(org: string, { requestId, agent, userId, message, history, tools, wait }: StartOptions): Promise<Run> {
    const body = { request_id: requestId, agent, user_id: userId, message, history, tools }
    const send = () => this.#send(org, 'POST', '/v1/runs', { body, wait })
    try {
      return toRun(await send())
    } catch (error) {
      const again = error instanceof NoAnswerError || (error instanceof ServiceError && [502, 503, 504].includes(error.status!))
      if (!again || !requestId) throw error
      await new Promise((resolve) => setTimeout(resolve, 500))
      return toRun(await send())
    }
  }

  async get(org: string, id: string, { wait }: Waiting = {}): Promise<Run> {
    return toRun(await this.#send(org, 'GET', this.#run(id), { wait }))
  }

  /** The company's latest runs. */
  async recent(org: string, { limit }: { limit?: number } = {}): Promise<Run[]> {
    const sent = (await this.#send(org, 'GET', '/v1/runs', { query: { limit } })) as unknown
    if (!Array.isArray(sent)) throw new ServiceError('The service sent something unexpected', 200)
    return sent.map(toRun)
  }

  /** Approves or refuses what waits. */
  async decide(org: string, id: string, { approvalId, approve, by, wait }: DecideOptions): Promise<Run> {
    // The service would take "yes" or 1 as true. Only a real true approves here
    if (typeof approve !== 'boolean') throw new TypeError('approve has to be true or false')
    return toRun(await this.#send(org, 'POST', `${this.#run(id)}/decision`, { body: { approval_id: approvalId, approve, by }, wait }))
  }

  async stop(org: string, id: string, { by, wait }: StopOptions): Promise<Run> {
    return toRun(await this.#send(org, 'POST', `${this.#run(id)}/stop`, { body: { by }, wait }))
  }

  #run(id: string): string {
    // Only the service's own ids, so that an id from a browser can't point the request elsewhere
    if (typeof id !== 'string' || !RUN_ID.test(id)) throw new NotFoundError('No such run', 404)
    return `/v1/runs/${id}`
  }

  async #send(org: string, method: string, path: string, { body, wait, query = {} }: Sending): Promise<any> {
    // The type check matters: a missing company would otherwise be sent as "undefined"
    if (typeof org !== 'string' || !ORG.test(org)) throw new TypeError('org has characters that the service does not take, or is too long')
    const address = new URL(this.url + path)
    for (const [name, value] of Object.entries({ ...query, wait })) if (value !== undefined) address.searchParams.set(name, String(value))
    const sending = body && JSON.stringify(body)
    let response: Response, text: string
    try {
      response = await fetch(address, {
        method,
        redirect: 'manual', // The key goes to this address only
        signal: AbortSignal.timeout((wait ?? 0) * 1000 + this.#timeoutMs),
        headers: { authorization: `Bearer ${this.#appKey}`, 'x-org-id': org, ...(body && { 'content-type': 'application/json' }) },
        body: sending,
      })
      text = await response.text()
    } catch (error: any) {
      throw new NoAnswerError(`No answer from ${this.url} (${error?.cause?.code ?? error?.name ?? 'unknown'})`)
    }
    return this.#read(response.status, text)
  }

  #read(status: number, text: string): unknown {
    let sent: any
    try {
      sent = JSON.parse(text)
    } catch {
      sent = undefined
    }
    if (status === 200 && typeof sent === 'object' && sent !== null) return sent
    const why = typeof sent?.error === 'string' ? sent.error : 'The service did not answer as expected'
    const Kind = ERRORS[status] ?? ServiceError
    throw new Kind(`${status}: ${why}`, status, Array.isArray(sent?.fields) ? sent.fields : undefined)
  }
}
