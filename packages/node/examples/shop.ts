// A small shop that uses MultiPaaS through this package: it offers two tools, starts a run, asks you to approve the
// refund, and shows the result. Made-up orders. Start it with examples/run.sh, which also starts the service.
// Node 22.18 and later runs TypeScript as it is.
import { randomUUID } from 'node:crypto'
import { pathToFileURL } from 'node:url'
import { createInterface } from 'node:readline/promises'
import express, { type Express } from 'express'
import { Client, Refused, Tools, expressHandler, memoryOnce } from 'multipaas'
import { z } from 'zod'

const ORG = 'demo-shop' // A real app takes the company and the user from its own sign-in
const USER = 'sam'

interface Order {
  org: string
  item: string
  price: number
  reported: string
  refunded: number
}

// The arguments that the model may send. They are checked before a function below runs, and give it its types
const OneOrder = z.object({ order: z.string() })
const Refund = z.object({ order: z.string(), amount: z.number().positive() })

export function makeShop(passKey: string): { app: Express; orders: Map<string, Order> } {
  const orders = new Map<string, Order>([['1001', { org: ORG, item: 'Blue mug', price: 24.5, reported: 'It arrived broken', refunded: 0 }]])
  const refundedBy = new Map<string, string>() // Which run refunded which order

  // The company comes from the pass, never from the model
  const orderOf = (org: string, order: string): Order => {
    const found = orders.get(order)
    if (!found || found.org !== org) throw new Refused('There is no such order')
    return found
  }

  // memoryOnce is for development. With a database, use postgresOnce
  const tools = new Tools({ client: 'shop', passKey, once: memoryOnce() })
    .read('find_order', OneOrder, ({ order }, { org }) => {
      const { org: _, ...shown } = orderOf(org, order)
      return { order, ...shown }
    })
    .change('refund_order', Refund, ({ order, amount }, { org, run }) => {
      const found = orderOf(org, order)
      // Check everything before the first change: Refused says that nothing was changed
      if (found.refunded) throw new Refused('It was refunded already')
      if (amount !== found.price) throw new Refused(`The refund has to be the full price, ${found.price}`)
      found.refunded = amount
      refundedBy.set(run, order)
      return { status: 'refunded', amount }
    })
    .evidence('refund_order', ({ order, amount }, { org }) => {
      const found = orderOf(org, order)
      return [
        { check: 'The customer reported a problem', ok: found.reported !== 'Nothing', detail: `Reported: ${found.reported}.` },
        { check: "It wasn't refunded before", ok: !found.refunded, detail: found.refunded ? 'It was refunded already.' : 'No refund yet.' },
        { check: 'The amount is the full price', ok: amount === found.price, detail: `The price was $${found.price}.` },
      ]
    })
    .check((_, { org, run }) => {
      const found = orders.get(refundedBy.get(run) ?? '')
      const confirmed = found?.org === org && found.refunded === found.price
      return { confirmed, detail: confirmed ? 'The refund is in the books.' : 'The books have no refund for this request.' }
    })

  // The tools' route reads the body as it arrived, so it comes before any express.json()
  const app = express()
  app.post('/agent-tools/:tool', express.raw({ type: () => true, limit: '64kb' }), expressHandler(tools))
  return { app, orders }
}

async function main(): Promise<void> {
  const { AGENTS_URL = 'http://127.0.0.1:8080', AGENTS_APP_KEY, AGENTS_PASS_KEY, PORT = '3200' } = process.env
  if (!AGENTS_APP_KEY || !AGENTS_PASS_KEY) throw new Error('Start this with examples/run.sh, which makes the keys')
  const client = new Client({ url: AGENTS_URL, appKey: AGENTS_APP_KEY })
  const server = makeShop(AGENTS_PASS_KEY).app.listen(Number(PORT), '127.0.0.1')
  const terminal = createInterface({ input: process.stdin, output: process.stdout })
  try {
    let run = await client.start(ORG, { requestId: randomUUID(), agent: 'support', userId: USER, wait: 30,
      message: 'Order 1001 arrived broken. Can I have my money back?' })
    while (run.status === 'waiting_for_approval') {
      console.log(`${run.approval.title}: ${JSON.stringify(run.approval.arguments)}`)
      for (const fact of run.approval.evidence) console.log(`  ${fact.ok ? 'yes' : 'no '}  ${fact.check}. ${fact.detail}`)
      const approve = (await terminal.question('Approve? (y/n) ')).trim().toLowerCase() === 'y'
      run = await client.decide(ORG, run.id, { approvalId: run.approval.id, approve, by: USER, wait: 30 })
    }
    console.log(`\n${run.status}, ${run.outcome}, confirmed: ${run.confirmed}\n${run.answer ?? run.reason}`)
  } finally {
    terminal.close()
    server.close()
    server.closeAllConnections()
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) await main()
