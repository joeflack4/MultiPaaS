// Needs Postgres in TEST_DATABASE_URL. It makes the README's table there, and removes it again.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, before, describe, test } from 'node:test'
import pg from 'pg'
import { Refused, Tools, postgresOnce } from '../dist/index.js'
import { PASS_KEY, call } from './helpers.mjs'

const url = process.env.TEST_DATABASE_URL
if (!url && process.env.REQUIRE_POSTGRES) throw new Error('TEST_DATABASE_URL is missing')

describe('postgresOnce', { skip: !url && 'TEST_DATABASE_URL is not set' }, () => {
  let pool
  before(async () => {
    pool = new pg.Pool({ connectionString: url })
    const table = /CREATE TABLE multipaas_once[^;]+;/.exec(readFileSync(new URL('../README.md', import.meta.url), 'utf8'))[0]
    await pool.query(`DROP TABLE IF EXISTS multipaas_once, refunds; ${table} CREATE TABLE refunds (orders text)`)
  })
  after(async () => {
    await pool.query('DROP TABLE multipaas_once, refunds')
    await pool.end()
  })

  const count = async () => Number((await pool.query('SELECT count(*) FROM refunds')).rows[0].count)
  const tools = (use) => new Tools({ client: 'shop', passKey: PASS_KEY, once: postgresOnce(pool), onError: () => {} }).change('refund_order', use)
  const refund = (key) => call('refund_order', {}, { claims: { key } })
  const insert = (db) => db.query("INSERT INTO refunds VALUES ('1001')")

  test('two identical calls at the same time make one change', async () => {
    const shop = tools(async (_, __, db) => {
      await insert(db)
      await new Promise((resolve) => setTimeout(resolve, 200))
      return { at: Math.random() }
    })
    const [first, second] = await Promise.all([shop.handle(refund('same')), shop.handle(refund('same'))])
    assert.equal(first.status, 200)
    assert.deepEqual(second, first)
    assert.deepEqual(await shop.handle(refund('same')), first)
    assert.equal(await count(), 1)
  })

  for (const [name, use, status] of [
    ['an error', async (_, __, db) => { await insert(db); throw new Error('broke') }, 500],
    ['Refused', async (_, __, db) => { await insert(db); throw new Refused('no') }, 422],
    ['a failed query that the tool caught', async (_, __, db) => { await insert(db); await db.query('SELECT nope').catch(() => {}); return {} }, 500],
    ['a tool that rolls back itself', async (_, __, db) => { await db.query('ROLLBACK'); return {} }, 500],
    ['an answer that is too long', async (_, __, db) => { await insert(db); return { x: 'x'.repeat(70_000) } }, 500],
  ]) {
    test(`after ${name}, neither the change nor the key is saved`, async () => {
      const before = await count()
      assert.equal((await tools(use).handle(refund(name))).status, status)
      assert.equal(await count(), before)
      assert.equal((await pool.query('SELECT 1 FROM multipaas_once WHERE key = $1', [name])).rowCount, 0)
    })
  }

  test('a second try does not wait for long, and is not told that nothing changed', async () => {
    let finish, started
    const running = new Promise((resolve) => (started = resolve))
    const shop = tools(() => (started(), new Promise((resolve) => (finish = resolve))))
    const first = shop.handle(refund('slow'))
    await running
    assert.equal((await shop.handle(refund('slow'))).status, 500)
    finish({})
    assert.equal((await first).status, 200)
  })
})
