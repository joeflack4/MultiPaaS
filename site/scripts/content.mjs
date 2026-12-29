/** Writes the pages of pages.mjs, and the handwritten ones of pages/, into src/content/docs. */
import { cpSync, existsSync, globSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { images, links, pages } from '../pages.mjs'
import { buildPages } from './pipeline.mjs'

const site = join(import.meta.dirname, '..')
const repo = join(site, '..')
const out = join(site, 'src/content/docs')

const made = buildPages(pages, (path) => readFileSync(join(repo, path), 'utf8'), { images, links })

// Everything here is made again, so that a page that was taken off the list doesn't stay
for (const folder of [out, join(site, 'src/assets/generated')]) rmSync(folder, { recursive: true, force: true })

const put = (path, text) => {
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, text)
}
for (const [path, text] of made.files) put(join(out, path), text)
for (const image of made.images) cpSync(join(repo, image), join(site, 'src/assets/generated', image))

const handwritten = globSync('**/*.mdx', { cwd: join(site, 'pages') })
for (const path of handwritten) {
  if (!/^(docs|node|python)\//.test(path)) throw new Error(`pages/${path} has to be under docs/, node/ or python/`)
  if (existsSync(join(out, path)) || existsSync(join(out, path.replace(/x$/, '')))) throw new Error(`pages/${path} has the same address as a made page`)
  put(join(out, path), readFileSync(join(site, 'pages', path)))
}

console.log(`content: ${made.files.size} pages from the repo, ${handwritten.length} handwritten`)
if (made.unlinked.length) console.log(`content: links to what isn't published, now plain text:\n  ${made.unlinked.join('\n  ')}`)
