// Needs Postgres in TEST_DATABASE_URL. It makes the README's table there, and removes it again.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { after, before, describe, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import pg from 'pg'
import { Refused, Tools, postgresOnce, type Tool } from 'multipaas'
import { PASS_KEY, call } from './helpers.ts'

const url = process.env.TEST_DATABASE_URL
if (!url && process.env.REQUIRE_POSTGRES) throw new Error('TEST_DATABASE_URL is missing')

describe('postgresOnce', { skip: !url && 'TEST_DATABASE_URL is not set' }, () => {
  let pool: pg.Pool
  type Change = Tool<Record<string, unknown>, pg.PoolClient>
  before(async () => {
    pool = new pg.Pool({ connectionString: url })
    const table = /CREATE TABLE IF NOT EXISTS multipaas_once[^;]+;/.exec(readFileSync(new URL('../README.md', import.meta.url), 'utf8'))?.[0]
    await pool.query(`DROP TABLE IF EXISTS multipaas_once, refunds; ${table} CREATE TABLE refunds (orders text)`)
  })
  after(async () => {
    await pool.query('DROP TABLE multipaas_once, refunds')
    await pool.end()
  })

  const count = async () => Number((await pool.query<{ count: string }>('SELECT count(*) FROM refunds')).rows[0]?.count)
  const tools = (use: Change) => new Tools({ client: 'shop', passKey: PASS_KEY, once: postgresOnce(pool), onError: () => {} }).change('refund_order', use)
  const refund = (key: string) => call('refund_order', {}, { claims: { key } })
  const insert = (db: pg.PoolClient) => db.query("INSERT INTO refunds VALUES ('1001')")

  test('two identical calls at the same time make one change', async () => {
    const shop = tools(async (_, __, db) => {
      await insert(db)
      await new Promise((resolve) => setTimeout(resolve, 200))
      return { at: Math.random() }
    })
    const both = await Promise.all([shop.handle(refund('same')), shop.handle(refund('same'))])
    assert.deepEqual(both.map((one) => one.status).sort(), [200, 503])
    assert.deepEqual(await shop.handle(refund('same')), both.find((one) => one.status === 200))
    assert.equal(await count(), 1)
  })

  const saved = async (key: string) => (await pool.query<{ answer: string | null }>('SELECT answer FROM multipaas_once WHERE key = $1', [key])).rows

  test('after Refused, neither the change nor the key is saved', async () => {
    const before = await count()
    const shop = tools(async (_, __, db) => { await insert(db); throw new Refused('no') })
    assert.equal((await shop.handle(refund('refused'))).status, 422)
    assert.equal(await count(), before)
    assert.deepEqual(await saved('refused'), [])
  })

  const broken: [string, Change][] = [
    ['an error', async (_, __, db) => { await insert(db); throw new Error('broke') }],
    ['a failed query that the tool caught', async (_, __, db) => { await insert(db); await db.query('SELECT nope').catch(() => {}); return {} }],
    ['a tool that rolls back itself', async (_, __, db) => { await db.query('ROLLBACK'); return {} }],
    ['an answer that is too long', async (_, __, db) => { await insert(db); return { x: 'x'.repeat(70_000) } }],
  ]
  for (const [name, use] of broken) {
    test(`after ${name}, the change is undone, the key stays, and it is not run again`, async () => {
      const before = await count()
      let runs = 0
      const shop = tools((...given) => (runs++, use(...given)))
      assert.equal((await shop.handle(refund(name))).status, 500)
      assert.equal((await shop.handle(refund(name))).status, 503)
      assert.equal(runs, 1)
      assert.equal(await count(), before)
      assert.deepEqual(await saved(name), [{ answer: null }])
    })
  }

  test('a payment outside the database is never tried again blindly', async () => {
    let paid = 0
    const shop = tools(() => {
      paid++
      throw new Error('paid, and then the answer was lost')
    })
    await shop.handle(refund('payment'))
    assert.equal((await shop.handle(refund('payment'))).status, 503)
    assert.equal(paid, 1)
  })

  test('a second try while the first runs gets a 503 at once', async () => {
    let finish = () => {}, started = () => {}
    const running = new Promise<void>((resolve) => (started = resolve))
    const shop = tools(async (_, __, db) => {
      await insert(db)
      started()
      await new Promise<void>((resolve) => (finish = resolve))
      return { ok: true }
    })
    const first = shop.handle(refund('slow'))
    await running
    const from = Date.now()
    assert.equal((await shop.handle(refund('slow'))).status, 503)
    assert.ok(Date.now() - from < 1000)
    finish()
    assert.equal((await first).status, 200)
    assert.deepEqual(await shop.handle(refund('slow')), await first)
  })

  test('after the app stopped halfway, the change is not made again until a person has looked', async (t) => {
    const before = await count()
    const app = `
      import pg from 'pg'
      import { postgresOnce } from 'multipaas'
      const pool = new pg.Pool({ connectionString: process.env.TEST_DATABASE_URL })
      await postgresOnce(pool).run('stopped', async (db) => {
        await db.query("INSERT INTO refunds VALUES ('1001')")
        console.log('inside')
        await new Promise(() => setInterval(() => {}, 1000))
      })`
    const child = spawn(process.execPath, ['--input-type=module', '-e', app], { cwd: fileURLToPath(new URL('..', import.meta.url)) })
    t.after(() => child.kill('SIGKILL'))
    await new Promise((resolve, reject) => {
      child.stdout.once('data', resolve)
      child.once('exit', () => reject(new Error('the app ended too soon')))
    })
    child.removeAllListeners('exit')
    child.kill('SIGKILL')
    await new Promise((resolve) => child.once('close', resolve))

    let runs = 0
    const shop = tools(async (_, __, db) => (runs++, await insert(db), {}))
    assert.equal((await shop.handle(refund('stopped'))).status, 503)
    assert.equal(runs, 0)
    assert.equal(await count(), before)
    await pool.query("DELETE FROM multipaas_once WHERE key = 'stopped'") // A person has seen that nothing happened
    assert.equal((await shop.handle(refund('stopped'))).status, 200)
    assert.equal(await count(), before + 1)
  })
})
