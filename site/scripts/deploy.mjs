/**
 * Puts dist/ online on Firebase Hosting, with the sign-in of `gcloud`. Started with `npm run deploy`, which builds and checks first.
 * With --undo it goes back to the version that was online before. See docs/site.md.
 */
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { globSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { gzipSync } from 'node:zlib'
import { siteUrl } from '../settings.mjs'

const PROJECT = process.env.DOCS_PROJECT ?? execFileSync('gh', ['variable', 'get', 'GCP_PROJECT_ID'], { encoding: 'utf8' }).trim()
const token = execFileSync('gcloud', ['auth', 'print-access-token'], { encoding: 'utf8' }).trim()
const API = 'https://firebasehosting.googleapis.com/v1beta1'

async function ask(method, path, body) {
  const response = await fetch(path.startsWith('https:') ? path : `${API}/${path}`, {
    method,
    headers: { authorization: `Bearer ${token}`, 'x-goog-user-project': PROJECT, 'content-type': Buffer.isBuffer(body) ? 'application/octet-stream' : 'application/json' },
    ...(body && { body: Buffer.isBuffer(body) ? body : JSON.stringify(body) }),
  })
  const text = await response.text()
  if (!response.ok) throw new Error(`${method} ${path.replace(PROJECT, '...')}: ${response.status} ${text.slice(0, 500)}`)
  return text && response.headers.get('content-type')?.includes('json') ? JSON.parse(text) : {}
}

const { hosting } = JSON.parse(readFileSync(join(import.meta.dirname, '../firebase.json'), 'utf8'))
const site = `sites/${hosting.site}`

async function undo() {
  const { releases = [] } = await ask('GET', `${site}/releases?pageSize=20`)
  const now = releases[0]?.version?.name
  const before = releases.find(({ version }) => version?.name !== now && version?.status === 'FINALIZED')
  if (!before) throw new Error('There is no version to go back to')
  await ask('POST', `${site}/releases?versionName=${before.version.name}`, { message: 'Undo' })
  console.log(`Back to the version of ${before.releaseTime}: ${siteUrl}`)
}

async function deploy() {
  const dist = join(import.meta.dirname, '../dist')
  const uploads = new Map() // Hash of the zipped file, and the file
  const files = {}
  for (const path of globSync('**/*', { cwd: dist }).filter((one) => statSync(join(dist, one)).isFile())) {
    const zipped = gzipSync(readFileSync(join(dist, path)), { level: 9 })
    const hash = createHash('sha256').update(zipped).digest('hex')
    uploads.set(hash, zipped)
    files[`/${path}`] = hash
  }
  // The same as firebase.json, in the API's words
  const config = {
    cleanUrls: hosting.cleanUrls,
    trailingSlashBehavior: hosting.trailingSlash ? 'ADD' : 'REMOVE',
    redirects: hosting.redirects.map(({ source, destination, type }) => ({ glob: source, location: destination, statusCode: type })),
    headers: hosting.headers.map(({ source, headers }) => ({ glob: source, headers: Object.fromEntries(headers.map(({ key, value }) => [key, value])) })),
  }
  const { name } = await ask('POST', `${site}/versions`, { config })
  const { uploadUrl, uploadRequiredHashes = [] } = await ask('POST', `${name}:populateFiles`, { files })
  for (let i = 0; i < uploadRequiredHashes.length; i += 20)
    await Promise.all(uploadRequiredHashes.slice(i, i + 20).map((hash) => ask('POST', `${uploadUrl}/${hash}`, uploads.get(hash))))
  await ask('PATCH', `${name}?updateMask=status`, { status: 'FINALIZED' })
  const commit = execFileSync('git', ['rev-parse', '--short=12', 'HEAD'], { encoding: 'utf8' }).trim()
  await ask('POST', `${site}/releases?versionName=${name}`, { message: commit })
  console.log(`Online: ${siteUrl} (${Object.keys(files).length} files, ${uploadRequiredHashes.length} new, from ${commit})`)
}

if (process.argv.includes('--undo')) await undo()
else {
  const changed = execFileSync('git', ['status', '--porcelain', '--', '..'], { encoding: 'utf8', cwd: join(import.meta.dirname, '..') }).trim()
  if (changed) throw new Error(`Commit these first, so that what is online can be made again:\n${changed}`)
  await deploy()
}
