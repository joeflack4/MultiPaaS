// Only checked by the compiler: that the types fit how an app uses the package, with no casts.
import { Client, Tools, expressHandler, fetchHandler, memoryOnce, postgresOnce, type PostgresClient, type Run } from 'multipaas'

interface Db extends PostgresClient {
  release(error?: Error | boolean): void
}
declare const pool: { connect(): Promise<Db> }

const inDatabase = new Tools({ client: 'shop', passKey: '', once: postgresOnce(pool) })
  .read('find', (_, { org }) => ({ org }))
  .change('refund', async (_, context, db) => db.query('SELECT 1', [context.key]))
const inMemory = new Tools({ client: 'shop', passKey: '', once: memoryOnce() }).change('refund', () => ({}))
const readOnly = new Tools({ client: 'shop', passKey: '' }).read('find', () => ({}))

export const handlers = [expressHandler(inDatabase), fetchHandler(inMemory), fetchHandler(readOnly)]

export async function use(client: Client): Promise<string | null> {
  const run: Run = await client.start('o', { requestId: 'r', agent: 'a', userId: 'u', message: 'm', wait: 5, tools: { refund: 'ask' } })
  return run.approval ? run.approval.title : run.answer
}
