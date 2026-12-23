/** Makes sure that a change with the same key is made once. */
import { Refused } from './refused.js'

export interface Once<Tx = unknown> {
  /**
   * Runs `work` for this key, or returns what it returned the first time. `work` gives the answer as JSON text.
   * If `work` throws Refused, nothing was changed, so the key is free again.
   * If a first try is still running, or nobody knows how it ended, this throws.
   */
  run(key: string, work: (tx: Tx) => Promise<string>): Promise<string>
}

const UNFINISHED = 'An earlier try of this change is running, or nobody knows how it ended'

/** For development only: the keys are lost at a restart, and two copies of the app don't share them. */
export function memoryOnce(): Once<undefined> {
  const answers = new Map<string, string | null>() // null: running, or ended in an unknown way
  return {
    async run(key, work) {
      if (answers.has(key)) {
        const first = answers.get(key)
        if (typeof first !== 'string') throw new Error(UNFINISHED)
        return first
      }
      answers.set(key, null)
      try {
        const answer = await work(undefined)
        answers.set(key, answer)
        return answer
      } catch (error) {
        if (error instanceof Refused) answers.delete(key)
        throw error
      }
    },
  }
}

/** What postgresOnce needs from a connection. A `pg` PoolClient has it. */
export interface PostgresClient {
  query(text: string, values?: unknown[]): Promise<{ rowCount: number | null; rows: any[] }>
  release(destroy?: boolean): void
}

export interface PostgresPool<C extends PostgresClient> {
  connect(): Promise<C>
}

/**
 * Keys in Postgres, in the same transaction as the change: a tool gets the connection as its third argument, and has to
 * make its change on it. Then both are saved, or neither is. It needs this table (see the README):
 *
 *   CREATE TABLE multipaas_once (key text PRIMARY KEY, answer text, made_at timestamptz NOT NULL DEFAULT now());
 */
export function postgresOnce<C extends PostgresClient>(pool: PostgresPool<C>): Once<C> {
  return {
    async run(key, work) {
      const db = await pool.connect()
      let broken = false
      try {
        await db.query('BEGIN')
        const answer = await inTransaction(db, key, work)
        await db.query('COMMIT')
        return answer
      } catch (error) {
        await db.query('ROLLBACK').catch(() => (broken = true))
        throw error
      } finally {
        db.release(broken)
      }
    },
  }
}

async function inTransaction<C extends PostgresClient>(db: C, key: string, work: (tx: C) => Promise<string>): Promise<string> {
  // A second try with the same key waits here for the first one to commit or roll back, but not for long
  await db.query("SET LOCAL lock_timeout = '5s'")
  const added = await db.query('INSERT INTO multipaas_once (key) VALUES ($1) ON CONFLICT (key) DO NOTHING', [key])
  await db.query('SET LOCAL lock_timeout TO DEFAULT')
  if (added.rowCount !== 1) {
    const { rows } = await db.query('SELECT answer FROM multipaas_once WHERE key = $1', [key])
    if (typeof rows[0]?.answer !== 'string') throw new Error(UNFINISHED)
    return rows[0].answer
  }
  const answer = await work(db)
  // Fails if a query of the tool's failed, even if the tool caught it: then Postgres would save nothing
  const saved = await db.query('UPDATE multipaas_once SET answer = $2 WHERE key = $1', [key, answer])
  if (saved.rowCount !== 1) throw new Error('The tool ended the transaction itself')
  return answer
}
