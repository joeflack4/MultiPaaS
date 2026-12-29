/** Type-checks the `ts` code blocks of the /node and /docs pages against the Node package's source. */
import { spawnSync } from 'node:child_process'
import { globSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { parse, walk } from './pipeline.mjs'

const site = join(import.meta.dirname, '..')
// Set MULTIPAAS_NODE_DIR to check against another copy of the package
const nodePackage = resolve(site, process.env.MULTIPAAS_NODE_DIR ?? '../packages/node')
const work = join(site, '.code-check')
rmSync(work, { recursive: true, force: true })
mkdirSync(work)

const content = join(site, 'src/content/docs')
let count = 0
for (const page of globSync('**/*.{md,mdx}', { cwd: content, exclude: ['**/reference/**'] })) {
  let n = 0
  for (const [node] of walk(parse(readFileSync(join(content, page), 'utf8')))) {
    if (node.type !== 'code' || !['ts', 'typescript'].includes(node.lang)) continue
    // `export {}` makes each block its own module
    writeFileSync(join(work, `${page.replace(/\.mdx?$/, '').replaceAll('/', '-')}-${++n}.ts`), `${node.value}\nexport {}\n`)
    count++
  }
}
if (!count) throw new Error('check_code: no TypeScript found')

writeFileSync(join(work, 'tsconfig.json'), JSON.stringify({
  compilerOptions: {
    target: 'es2023', lib: ['es2023'], module: 'preserve', moduleDetection: 'force', moduleResolution: 'bundler', strict: true, noEmit: true, skipLibCheck: true,
    types: ['node'], typeRoots: ['../node_modules/@types'],
    paths: {
      multipaas: [join(nodePackage, 'src/index.ts')],
      express: ['../node_modules/@types/express'],
      '*': ['../node_modules/@types/*', '../node_modules/*'],
    },
  },
  include: ['*.ts', '../code-prelude.d.ts'],
}, null, 2))

const tsc = spawnSync(process.execPath, [join(site, 'node_modules/typescript/bin/tsc'), '-p', work], { stdio: 'inherit' })
if (tsc.status !== 0) process.exit(1)
console.log(`check_code: ${count} blocks are fine`)
