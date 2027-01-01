// Only checked by the compiler: what an app can write without casts, and which mistakes don't compile.
import { type } from 'arktype'
import express from 'express'
import {
  Client, Tools, expressHandler, fetchHandler, memoryOnce, postgresOnce,
  type ArgumentsSchema, type DoneRun, type PostgresClient, type Run, type Step, type WaitingRun,
} from 'multipaas'
import pg from 'pg'
import * as v from 'valibot'
import { z } from 'zod'

type Same<A, B> = (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false
/** Compiles only if `value` is exactly a T. */
const is = <T>() => <V>(_value: V, _same: Same<V, T>): void => {}

const passKey = 'x'.repeat(32)
const Order = z.object({ order: z.string() })
const make = () => new Tools({ client: 'shop', passKey, once: memoryOnce() })

// ---- Arguments

make()
  .read('zod', Order, (args) => (is<{ order: string }>()(args, true), {}))
  .read('valibot', v.object({ order: v.string(), amount: v.optional(v.number(), 1) }), (args) => (is<{ order: string; amount: number }>()(args, true), {}))
  .read('arktype', type({ order: 'string' }), (args) => (is<{ order: string }>()(args, true), {}))
  .read('changed_by_the_schema', z.object({ day: z.string().transform((day) => new Date(day)) }), ({ day }) => (is<Date>()(day, true), {}))
  .read('no_schema', (args) => (is<Record<string, unknown>>()(args, true), {}))
  .read('no_arguments', () => ({}))

// @ts-expect-error Without a schema nothing is known about an argument
make().read('find', ({ order }) => ({ order: order.toUpperCase() }))
// @ts-expect-error The schema has no such argument
make().read('find', Order, ({ amount }) => ({ amount }))
// @ts-expect-error A tool's arguments are an object
make().read('find', z.string(), () => ({}))
// @ts-expect-error A list isn't an answer
make().read('find', () => [])
// @ts-expect-error A text isn't an answer
make().read('find', () => 'yes')
// @ts-expect-error Neither is nothing
make().read('find', () => {})
// @ts-expect-error Nor a promise of a list
make().read('find', async () => [1])
interface Found { order: string }
make().read('find', Order, async ({ order }): Promise<Found> => ({ order }))

// ---- Evidence and the check

const facts = [{ check: 'It exists', ok: true, detail: 'Yes' }]
const shop = make().read('find_order', () => ({})).change('refund_order', z.object({ order: z.string(), amount: z.number() }), () => ({}))
shop
  .evidence('refund_order', (args, { org }) => (is<{ order: string; amount: number }>()(args, true), org ? facts : []))
  .evidence('find_order', async (args) => (is<Record<string, unknown>>()(args, true), facts))
// @ts-expect-error There is no such tool
shop.evidence('refund_ordr', () => facts)
// @ts-expect-error A fact needs its words
shop.evidence('refund_order', () => [{ ok: true }])
// @ts-expect-error Not registered yet
make().evidence('refund_order', () => facts)

declare const anyName: string
declare const oneOfTwo: 'find_order' | 'other'
// @ts-expect-error A name that isn't known when this is compiled says nothing about other tools
make().read(anyName, Order, () => ({})).evidence('refund_order', () => facts)
// @ts-expect-error Nor does a choice of names
make().read(oneOfTwo, Order, () => ({})).evidence('find_order', () => facts)

shop.check(({ outcome }, { run }) => ({ confirmed: outcome === run }))
shop.check(async () => ({ confirmed: false, detail: 'It is missing' }))
// @ts-expect-error A typing mistake
shop.check(() => ({ confirmd: true }))
// @ts-expect-error Only true or false
shop.check(() => ({ confirmed: 'yes' }))

// ---- What `once` gives to a change

const inPg = new Tools({ client: 'shop', passKey, once: postgresOnce(new pg.Pool()) })
  .change('refund', Order, async (_, { key }, db) => {
    is<pg.PoolClient>()(db, true)
    const { rows } = await db.query<{ id: string }>('SELECT $1 AS id', [key])
    return { id: rows[0]?.id }
  })
  .read('find', (_, __, nothing) => (is<undefined>()(nothing, true), {}))
interface Db extends PostgresClient {
  mine: true
}
declare const ownPool: { connect(): Promise<Db> }
new Tools({ client: 'shop', passKey, once: postgresOnce(ownPool) }).change('refund', (_, __, db) => ({ mine: db.mine }))
// @ts-expect-error That isn't a pool
postgresOnce({ connect: () => 1 })

// ---- Adapters

const app = express()
app.post('/agent-tools/:tool', express.raw({ type: () => true, limit: '64kb' }), expressHandler(inPg))
app.post('/all/:tool', expressHandler(shop))
export const POST: (request: Request) => Promise<Response> = fetchHandler(shop)
export const anySchema = (schema: ArgumentsSchema): unknown => make().read('any', schema, (args) => args)

// ---- Runs

export async function use(client: Client): Promise<string | null> {
  const run: Run = await client.start('o', { requestId: 'r', agent: 'a', userId: 'u', message: 'm', wait: 5, tools: { refund: 'ask' } })
  // @ts-expect-error It may not wait, and then there is no approval
  void run.approval.title
  // @ts-expect-error No such status
  if (run.status === 'finished') return null
  switch (run.status) {
    case 'running':
      return null
    case 'waiting_for_approval':
      is<WaitingRun>()(run, true)
      return run.approval.title
    case 'done':
      is<DoneRun>()(run, true)
      return `${run.outcome.toUpperCase()} ${run.endedAt.slice(0, 10)}`
    case 'failed':
    case 'stopped':
      return run.reason
  }
}
// @ts-expect-error The mode "on" would loosen a tool
void ((client: Client) => client.start('o', { requestId: 'r', agent: 'a', userId: 'u', message: 'm', tools: { refund: 'on' } }))
// @ts-expect-error Only true or false approves
void ((client: Client) => client.decide('o', 'id', { approvalId: 'a', approve: 'yes', by: 'u' }))

export function describe(step: Step): string {
  if (step.kind === 'tool') return `${step.tool}: ${step.refused ? step.rule : JSON.stringify(step.result)}`
  // @ts-expect-error A model step has no tool
  if (step.kind === 'model') return step.tool
  return step.kind === 'approval' ? `${step.by}: ${step.approved}` : step.at
}

// ---- Deleting and the dashboard

// @ts-expect-error Whose?
void ((client: Client) => client.deleteRuns('o', {}))
// @ts-expect-error Only one of the two
void ((client: Client) => client.deleteRuns('o', { userId: 'u', all: true }))
declare const maybeUser: string | undefined
// @ts-expect-error A user who may be missing
void ((client: Client) => client.deleteRuns('o', { userId: maybeUser }))
// @ts-expect-error An app can't let an owner in
void ((client: Client) => client.dashboardLink({ userId: 'u', role: 'owner' }))
// @ts-expect-error Who is staff has to be said
void ((client: Client) => client.help.handle({ method: 'GET', url: '/config', org: 'o', user: 'u' }))
