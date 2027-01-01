/** An app's functions, offered to the service as tools. */
import { createSecretKey, type KeyObject } from 'node:crypto'
import { isObject } from './json.js'
import { Busy, type Once } from './once.js'
import { readPass, type Pass } from './pass.js'
import { Refused } from './refused.js'
import type { Fact } from './run.js'
import { checkArguments, isSchema, type ArgumentsSchema, type StandardSchemaV1 } from './schema.js'

export const MAX_BYTES: number = 64 * 1024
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

/** A tool's arguments when it has no schema. The model wrote them, so check each one before you use it. */
export type Arguments = Record<string, unknown>

/** What a tool returns: an object that can be written as JSON, up to 64 KB. Not a list. */
export type Result = object & { readonly [Symbol.iterator]?: never; readonly then?: never }

/** A function behind a tool. `tx` is what your `once` gives to a change, such as a database connection in a transaction. */
export type Tool<Args = Arguments, Tx = undefined> = (args: Args, context: Context, tx: Tx) => Result | Promise<Result>

/** Finds the facts for and against one use of a tool, up to 20. It only reads. */
export type Evidence<Args = Arguments> = (args: Args, context: Context) => readonly Fact[] | Promise<readonly Fact[]>

/** Was the work really done? */
export interface Checked {
  confirmed: boolean
  /** What is missing, for the model to read. */
  detail?: string | undefined
}

/** Looks whether the work of `context.run` was really done, in the app's own data. `outcome` is what the model says. It only reads. */
export type Check = (args: { outcome: string }, context: Context) => Checked | Promise<Checked>

/** For {@link Tools}. */
export interface ToolsOptions<Tx> {
  /** This client's name, as in the service's AGENTS_CLIENT. */
  client: string
  /** The service's AGENTS_PASS_KEY. */
  passKey: string
  /** Needed for tools that change something. */
  once?: Once<Tx> | undefined
  /** Told about an error that was answered with a 500. By default only its kind is logged. */
  onError?: ((error: unknown, tool: string) => void) | undefined
}

/** One call of the service, for `tools.handle`. */
export interface Call {
  /** The tool's name, from the address. */
  tool: string
  /** The Authorization header. */
  authorization: string | null | undefined
  /** The body, exactly as it arrived. */
  body: Uint8Array
}

/** What to answer the service with. */
export interface Answer {
  status: number
  answer: Record<string, unknown>
}

const no = (status: number, error: string): Answer => ({ status, answer: { error } })
const logKind = (error: unknown, tool: string) => console.error(`multipaas: ${tool} failed (${error instanceof Error ? error.name : typeof error})`)

/** The arguments in the body, or null. Keys named __proto__ are dropped, so that copying them can't change an object's type. */
function readArguments(body: Uint8Array): Record<string, unknown> | null {
  try {
    const sent: unknown = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body), (key, value: unknown) => (key === '__proto__' ? undefined : value))
    return isObject(sent) && isObject(sent['arguments']) ? sent['arguments'] : null
  } catch {
    return null
  }
}

/** The answer as JSON text. It has to be an object, and no longer than the service takes. */
function write(value: unknown): string {
  const written = JSON.stringify(value) as string | undefined // Undefined for a function, or for nothing
  if (!written?.startsWith('{')) throw new TypeError('A tool has to return an object')
  if (Buffer.byteLength(written) > MAX_BYTES) throw new RangeError('The answer is longer than 64 KB')
  return written
}

/** True for one exact name, such as 'refund_order'. False for `string`, a pattern or a choice of names. */
type IsOneName<Name extends string, Each = Name> =
  {} extends Record<Name, 1> ? false : Each extends Name ? ([Name] extends [Each] ? true : false) : never

/** What a new tool adds to the type of {@link Tools}. Nothing if its name isn't known when the app is compiled. */
export type Added<Name extends string, Args> = false extends IsOneName<Name> ? {} : Record<Name, Args>

/** A registered tool. Its types are known where it's registered, and checked by then. */
interface Registration<Tx> {
  changes: boolean
  schema: ArgumentsSchema | undefined
  use: Tool<object, Tx>
}

/** The arguments of `read` and `change` after the name: a function, or a schema and a function. */
function parts<Tx>(name: string, first: unknown, second: unknown): Omit<Registration<Tx>, 'changes'> {
  const [schema, use] = second === undefined ? [undefined, first] : [first, second]
  // ArkType's schemas are functions too, so one without its function would otherwise be taken for the tool
  if (typeof use !== 'function' || isSchema(use)) throw new TypeError(`The tool ${name} has no function`)
  if (schema !== undefined && !isSchema(schema)) throw new TypeError(`The schema of ${name} doesn't follow Standard Schema`)
  return { schema, use: use as Tool<object, Tx> }
}

/**
 * The app's functions, offered to the service as tools. Each call is checked: the signed pass, the size and the arguments.
 *
 * Register a tool with `read` or `change`, with a schema for its arguments if you can: they're then checked before your function runs, and it
 * gets them with their types. Any library that follows [Standard Schema](https://standardschema.dev) works, such as Zod, Valibot or ArkType.
 *
 * The type remembers which tools there are, so keep what these methods return, or write them as one chain as here.
 *
 * @example
 * ```ts
 * import { Refused, Tools, postgresOnce } from 'multipaas'
 * import { z } from 'zod'
 *
 * const tools = new Tools({ client: 'shop', passKey: process.env.AGENTS_PASS_KEY!, once: postgresOnce(pool) })
 *   .read('find_order', z.object({ order: z.string() }), ({ order }, { org }) => findOrder(org, order))
 *   .change('refund_order', z.object({ order: z.string(), amount: z.number() }), async ({ order, amount }, { org }, db) => {
 *     const { rowCount } = await db.query('UPDATE orders SET refunded = $3 WHERE org = $1 AND id = $2 AND refunded = 0', [org, order, amount])
 *     if (!rowCount) throw new Refused('There is no such order, or it was refunded already')
 *     return { status: 'refunded' }
 *   })
 *   .evidence('refund_order', async ({ order }, { org }) => [
 *     { check: 'The order exists', ok: await orderExists(org, order), detail: `Order ${order}` },
 *   ])
 *   .check(async (_, { org, run }) => ({ confirmed: await wasRefundedBy(org, run) }))
 * ```
 *
 * @typeParam Tx - What a change gets as its third argument. It follows from `once`.
 * @typeParam Registered - The registered tools: each name with the type of its arguments. It grows with each `read` and `change`.
 */
export class Tools<Tx = undefined, Registered extends object = {}> {
  /** This client's name. */
  readonly client: string
  readonly #secret: KeyObject
  readonly #once: Once<Tx> | undefined
  readonly #onError: (error: unknown, tool: string) => void
  readonly #tools = new Map<string, Registration<Tx>>()
  readonly #evidence = new Map<string, Evidence<object>>()
  #check: Check | undefined

  constructor({ client, passKey, once, onError = logKind }: ToolsOptions<Tx>) {
    if (!client) throw new TypeError('client is missing')
    if (typeof passKey !== 'string' || passKey.length < 32) throw new TypeError('passKey needs at least 32 characters')
    this.client = client
    this.#secret = createSecretKey(Buffer.from(passKey))
    this.#once = once
    this.#onError = onError
  }

  /**
   * A tool that only reads, with a schema for its arguments. Arguments that don't fit are refused, and the model reads why.
   *
   * @example
   * ```ts
   * tools.read('find_order', z.object({ order: z.string() }), ({ order }, { org }) => findOrder(org, order))
   * ```
   */
  read<Name extends string, Schema extends ArgumentsSchema>(
    name: Name, schema: Schema, use: Tool<StandardSchemaV1.InferOutput<Schema>>,
  ): Tools<Tx, Registered & Added<Name, StandardSchemaV1.InferOutput<Schema>>>
  /** A tool that only reads, without a schema: its arguments are `unknown`, so check each one yourself. */
  read<Name extends string>(name: Name, use: Tool): Tools<Tx, Registered & Added<Name, Arguments>>
  read(name: string, first: unknown, second?: unknown): unknown {
    return this.#add(name, false, first, second)
  }

  /**
   * A tool that changes something, with a schema for its arguments. It isn't run twice with the same key.
   *
   * Throw {@link Refused} to say no, and only if nothing was changed. After any other error nobody knows, so it isn't run again.
   *
   * @example
   * ```ts
   * tools.change('close_ticket', z.object({ ticket: z.string() }), async ({ ticket }, { org }, db) => {
   *   const { rowCount } = await db.query("UPDATE tickets SET state = 'closed' WHERE org = $1 AND id = $2", [org, ticket])
   *   if (!rowCount) throw new Refused('There is no such ticket')
   *   return { status: 'closed' }
   * })
   * ```
   */
  change<Name extends string, Schema extends ArgumentsSchema>(
    name: Name, schema: Schema, use: Tool<StandardSchemaV1.InferOutput<Schema>, Tx>,
  ): Tools<Tx, Registered & Added<Name, StandardSchemaV1.InferOutput<Schema>>>
  /** A tool that changes something, without a schema: its arguments are `unknown`, so check each one yourself. */
  change<Name extends string>(name: Name, use: Tool<Arguments, Tx>): Tools<Tx, Registered & Added<Name, Arguments>>
  change(name: string, first: unknown, second?: unknown): unknown {
    if (!this.#once) throw new TypeError('A tool that changes something needs `once`')
    return this.#add(name, true, first, second)
  }

  /**
   * The facts that the service asks for before it uses the tool `name`, which has to be registered already. The arguments are the ones that the
   * model wants to use, checked with that tool's schema. If they don't fit, that is the answer, and your function isn't asked.
   *
   * @example
   * ```ts
   * tools.evidence('refund_order', async ({ order }, { org }) => [
   *   { check: 'The order exists', ok: await orderExists(org, order), detail: `Order ${order}` },
   * ])
   * ```
   */
  evidence<Name extends keyof Registered & string>(name: Name, facts: Evidence<Registered[Name]>): this {
    if (!this.#tools.has(name)) throw new TypeError(`There is no tool named ${name} yet, so there can't be evidence for it`)
    if (this.#evidence.has(name)) throw new TypeError(`There is evidence for ${name} already`)
    this.#evidence.set(name, facts as Evidence<object>)
    return this
  }

  /**
   * Was the work of this run really done? Look in the app's own data for `context.run`: earlier work says nothing about this one.
   *
   * @example
   * ```ts
   * tools.check(async (_, { org, run }) => {
   *   const confirmed = await wasRefundedBy(org, run)
   *   return { confirmed, detail: confirmed ? 'The refund is in the books.' : 'The books have no refund for this request.' }
   * })
   * ```
   */
  check(use: Check): this {
    if (this.#check) throw new TypeError('There is a check already')
    this.#check = use
    return this
  }

  #add(name: string, changes: boolean, first: unknown, second: unknown): this {
    if (!NAME.test(name) || RESERVED.includes(name)) throw new TypeError(`A tool can't be named ${name}`)
    if (this.#tools.has(name)) throw new TypeError(`There is a tool named ${name} already`)
    this.#tools.set(name, { changes, ...parts<Tx>(name, first, second) })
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
    const ok = (written: string): Answer => ({ status: 200, answer: JSON.parse(written) as Record<string, unknown> })
    if (name === 'evidence') return ok(write({ evidence: await this.#facts(args, context) }))
    if (name === 'check') {
      if (!this.#check) return no(404, 'There is no check')
      const { outcome } = args
      if (typeof outcome !== 'string') return no(422, 'Wrong request')
      return ok(write(await this.#check({ outcome }, context)))
    }
    const tool = this.#tools.get(name)
    if (!tool) return no(404, 'There is no such tool')
    const check = async (): Promise<object> => {
      if (!tool.schema) return args
      try {
        return await checkArguments(tool.schema, args)
      } catch (error) {
        if (!tool.changes || error instanceof Refused) throw error
        this.#tell(error, name) // The app's mistake. Refused all the same, as the tool didn't run: its key must stay free
        throw new Refused("The arguments couldn't be checked")
      }
    }
    const use = async (tx: Tx): Promise<string> => write(await tool.use(await check(), context, tx))
    if (!tool.changes) return ok(await use(undefined as Tx))
    if (!this.#once) throw new TypeError('A tool that changes something needs `once`') // change() saw to it
    // The arguments are checked in there too. Before it, a repeat of a change that was made could get a 4xx, for example after the schema changed
    return ok(await this.#once.run(pass.key, use))
  }

  async #facts({ tool: name, arguments: wanted }: Arguments, context: Context): Promise<readonly Fact[]> {
    const facts = typeof name === 'string' ? this.#evidence.get(name) : undefined
    if (typeof name !== 'string' || !facts || !isObject(wanted)) throw new Refused('There is nothing to check for this')
    const schema = this.#tools.get(name)?.schema
    if (!schema) return facts(wanted, context)
    let args: object
    try {
      args = await checkArguments(schema, wanted)
    } catch (error) {
      if (!(error instanceof Refused)) throw error
      // As a fact, because the model reads why a fact is against it. Of a 4xx it would only hear that the evidence couldn't be checked
      return [{ check: 'The arguments are right', ok: false, detail: error.message }]
    }
    return facts(args, context)
  }
}
