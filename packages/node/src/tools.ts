/** An app's functions, offered to the service as tools. */
import { createSecretKey, type KeyObject } from 'node:crypto'
import { Busy, type Once } from './once.js'
import { readPass, type Pass } from './pass.js'
import { Refused } from './refused.js'

export const MAX_BYTES = 64 * 1024
const NAME = /^[a-z][a-z0-9_]{0,60}$/ // As in the agents file
const RESERVED = ['check', 'evidence', 'finish']

/** Who and which run, from the pass. Never take these from the arguments, which the model wrote. */
export interface Context {
  readonly org: string
  readonly user: string
  readonly run: string
  /** The same for the same change in the same run. Give it to other systems as their idempotency key. */
  readonly key: string
}

/** A function behind a tool. The model wrote `args`: check them as you would any input. */
export type Tool<Tx = unknown> = (args: any, context: Context, tx: Tx) => object | Promise<object>

export interface Fact {
  check: string
  ok: boolean
  detail: string
}
/** The facts for and against one use of a tool, from the app's own data. */
export type Evidence = (args: any, context: Context) => Fact[] | Promise<Fact[]>

export interface ToolsOptions<Tx> {
  /** This client's name, as in the service's AGENTS_CLIENT. */
  client: string
  /** The service's AGENTS_PASS_KEY. */
  passKey: string
  /** Needed for tools that change something. */
  once?: Once<Tx>
  /** Told about an error that was answered with a 500. By default only its kind is logged. */
  onError?: (error: unknown, tool: string) => void
}

export interface Call {
  /** The tool's name, from the address. */
  tool: string
  /** The Authorization header. */
  authorization: string | null | undefined
  /** The body, exactly as it arrived. */
  body: Uint8Array
}

export interface Answer {
  status: number
  answer: Record<string, unknown>
}

const no = (status: number, error: string): Answer => ({ status, answer: { error } })
const logKind = (error: unknown, tool: string) => console.error(`multipaas: ${tool} failed (${error instanceof Error ? error.name : typeof error})`)

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)

/** The arguments in the body, or null. Keys named __proto__ are dropped, so that copying them can't change an object's type. */
function readArguments(body: Uint8Array): Record<string, unknown> | null {
  try {
    const sent: unknown = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body), (key, value) => (key === '__proto__' ? undefined : value))
    return isObject(sent) && isObject(sent.arguments) ? sent.arguments : null
  } catch {
    return null
  }
}

/** The answer as JSON text. It has to be an object, and no longer than the service takes. */
function write(value: unknown): string {
  const written: string | undefined = JSON.stringify(value)
  if (!written?.startsWith('{')) throw new TypeError('A tool has to return an object')
  if (Buffer.byteLength(written) > MAX_BYTES) throw new RangeError('The answer is longer than 64 KB')
  return written
}

export class Tools<Tx = undefined> {
  readonly client: string
  readonly #secret: KeyObject
  readonly #once: Once<Tx> | undefined
  readonly #onError: (error: unknown, tool: string) => void
  readonly #tools = new Map<string, { changes: boolean; use: Tool<Tx> }>()
  readonly #evidence = new Map<string, Evidence>()
  #check: Tool<undefined> | undefined

  constructor({ client, passKey, once, onError = logKind }: ToolsOptions<Tx>) {
    if (!client) throw new TypeError('client is missing')
    if (typeof passKey !== 'string' || passKey.length < 32) throw new TypeError('passKey needs at least 32 characters')
    this.client = client
    this.#secret = createSecretKey(Buffer.from(passKey))
    this.#once = once
    this.#onError = onError
  }

  /** A tool that only reads. */
  read(name: string, use: Tool<undefined>): this {
    return this.#add(name, false, use as Tool<Tx>)
  }

  /** A tool that changes something. It isn't run twice with the same key. */
  change(name: string, use: Tool<Tx>): this {
    if (!this.#once) throw new TypeError('A tool that changes something needs `once`')
    return this.#add(name, true, use)
  }

  /** The facts that the service asks for before it uses the tool `name`. */
  evidence(name: string, facts: Evidence): this {
    if (this.#evidence.has(name)) throw new TypeError(`There is evidence for ${name} already`)
    this.#evidence.set(name, facts)
    return this
  }

  /** Was the work of this run really done? Return { confirmed, detail }, from the app's own data for `context.run`. */
  check(use: Tool<undefined>): this {
    if (this.#check) throw new TypeError('There is a check already')
    this.#check = use
    return this
  }

  #add(name: string, changes: boolean, use: Tool<Tx>): this {
    if (!NAME.test(name) || RESERVED.includes(name)) throw new TypeError(`A tool can't be named ${name}`)
    if (this.#tools.has(name)) throw new TypeError(`There is a tool named ${name} already`)
    this.#tools.set(name, { changes, use })
    return this
  }

  /** Answers one tool call of the service. Send `answer` as JSON with `status`. */
  async handle({ tool, authorization, body }: Call): Promise<Answer> {
    if (!(body instanceof Uint8Array)) throw new TypeError('body has to be the bytes as they arrived')
    const pass = readPass(this.#secret, this.client, tool, authorization, body)
    if (!pass) return no(401, 'Wrong pass')
    if (body.length > MAX_BYTES) return no(413, 'Too long')
    const args = readArguments(body)
    if (!args) return no(422, 'Wrong request')
    try {
      return await this.#use(tool, args, pass)
    } catch (error) {
      if (error instanceof Refused) return no(422, error.message.slice(0, 500))
      if (error instanceof Busy) return no(503, "This was started before, and how it ended isn't known") // Never a 4xx
      // Anything else: nobody knows whether a change was made, so never a 4xx
      this.#tell(error, tool)
      return no(500, 'Something went wrong in the app')
    }
  }

  #tell(error: unknown, tool: string): void {
    try {
      this.#onError(error, tool)
    } catch {
      logKind(error, tool) // handle() never rejects because of the app's own logging
    }
  }

  async #use(name: string, args: Record<string, unknown>, pass: Pass): Promise<Answer> {
    const context: Context = Object.freeze({ org: pass.org, user: pass.sub, run: pass.run, key: pass.key })
    const ok = (written: string): Answer => ({ status: 200, answer: JSON.parse(written) })
    if (name === 'evidence') return ok(write({ evidence: await this.#facts(args, context) }))
    if (name === 'check') {
      if (!this.#check) return no(404, 'There is no check')
      return ok(write(await this.#check(args, context, undefined)))
    }
    const tool = this.#tools.get(name)
    if (!tool) return no(404, 'There is no such tool')
    if (!tool.changes) return ok(write(await tool.use(args, context, undefined as Tx)))
    return ok(await this.#once!.run(pass.key, async (tx) => write(await tool.use(args, context, tx))))
  }

  async #facts({ tool, arguments: wanted }: Record<string, unknown>, context: Context): Promise<Fact[]> {
    const facts = typeof tool === 'string' ? this.#evidence.get(tool) : undefined
    if (!facts) throw new Refused('There is nothing to check for this')
    return facts(wanted, context)
  }
}
