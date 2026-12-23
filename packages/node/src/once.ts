/** Makes sure that a change with the same key is made once, however often it is asked for. */
import { Refused } from './refused.js'

export interface Once<Tx = unknown> {
  /**
   * Runs `work` for this key, or returns what it returned the first time. `work` gives the answer as JSON text.
   * To keep the keys somewhere else, write your own:
   * 1. Save the key as started, and commit that, before the change. Only one caller may manage to.
   * 2. If the key was there: return its saved answer. Without one, throw Busy, since nobody knows how the change ended.
   * 3. Call `work(db)`. Save its answer in the same transaction as the change.
   * 4. If `work` throws Refused, nothing was changed: remove the key. After any other error, keep it.
   */
  run(key: string, work: (tx: Tx) => Promise<string>): Promise<string>
}

/** This change was started before, and hasn't ended or nobody knows how it did. It's answered with a 503. */
export class Busy extends Error {
  override name = 'Busy'
}

/** For development only: the keys are lost at a restart, and two copies of the app don't share them. */
export function memoryOnce(): Once<undefined> {
  const answers = new Map<string, string | null>() // null: started
  return {
    async run(key, work) {
      if (answers.has(key)) {
        const first = answers.get(key)
        if (typeof first !== 'string') throw new Busy()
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
 * Keeps the keys in Postgres, in the database that your changes are in. That a change started is saved and committed
 * first. Then the tool gets a connection inside a transaction as its third argument: make the change on it, and the change
 * and its saved answer are committed together, or not at all. So also after a crash, or for a change outside this database,
 * a repeat is never made blindly: it gets a 5xx until a person has looked, and removed the row if nothing happened.
 *
 * It needs this table, the same as the Python package's (see the README):
 *
 *   CREATE TABLE IF NOT EXISTS multipaas_once (
 *     key text PRIMARY KEY,  -- From the pass
 *     answer text,           -- Empty: started, and not known to have ended
 *     made_at timestamptz NOT NULL DEFAULT now()
 *   )
 */
export function postgresOnce<C extends PostgresClient>(pool: PostgresPool<C>): Once<C> {
  return {
    async run(key, work) {
      const db = await pool.connect()
      let broken = false
      const spoil = () => void (broken = true)
      try {
        // Outside any transaction, so it's committed before the change starts
        const added = await db.query('INSERT INTO multipaas_once (key) VALUES ($1) ON CONFLICT (key) DO NOTHING', [key])
        if (added.rowCount !== 1) return await savedAnswer(db, key)
        try {
          return await inTransaction(db, key, work)
        } catch (error) {
          await db.query('ROLLBACK').catch(spoil)
          // If removing fails, the key stays and a repeat gets a 5xx. This change is still refused
          if (error instanceof Refused) await db.query('DELETE FROM multipaas_once WHERE key = $1', [key]).catch(spoil)
          throw error
        }
      } finally {
        db.release(broken)
      }
    },
  }
}

async function savedAnswer(db: PostgresClient, key: string): Promise<string> {
  const { rows } = await db.query('SELECT answer FROM multipaas_once WHERE key = $1', [key])
  if (typeof rows[0]?.answer !== 'string') throw new Busy()
  return rows[0].answer
}

async function inTransaction<C extends PostgresClient>(db: C, key: string, work: (tx: C) => Promise<string>): Promise<string> {
  await db.query('BEGIN')
  await db.query('SAVEPOINT multipaas')
  const answer = await work(db)
  // Fails if the tool ended the transaction itself, or caught a failed query of its own: Postgres would save nothing
  await db.query('RELEASE SAVEPOINT multipaas')
  await db.query('UPDATE multipaas_once SET answer = $2 WHERE key = $1', [key, answer])
  await db.query('COMMIT')
  return answer
}
