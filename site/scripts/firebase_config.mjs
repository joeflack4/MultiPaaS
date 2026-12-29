/** Writes firebase.json for the built site. The script hashes of its CSP come from dist, so this runs after the build. */
import { createHash } from 'node:crypto'
import { globSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { parse } from 'parse5'
import settings from '../settings.mjs'

/** The hashes of every inline script in the pages, so that no other inline script may run. */
export function scriptHashes(pages) {
  const hashes = new Set()
  const visit = (node) => {
    const attrs = Object.fromEntries((node.attrs ?? []).map((a) => [a.name, a.value]))
    const runs = !attrs.type || ['module', 'text/javascript'].includes(attrs.type)
    if (node.nodeName === 'script' && runs && !('src' in attrs)) {
      const code = node.childNodes.map((c) => c.value).join('')
      hashes.add(`'sha256-${createHash('sha256').update(code).digest('base64')}'`)
    }
    if (Object.keys(attrs).some((name) => /^on[a-z]+$/.test(name))) throw new Error('A page has an inline event handler, which the CSP blocks')
    for (const child of node.childNodes ?? []) visit(child)
    if (node.content) visit(node.content)
  }
  for (const page of pages) visit(parse(page))
  return [...hashes].sort()
}

export function config({ searchEngines }, hashes) {
  const csp = [
    "default-src 'self'",
    // Pagefind searches with WebAssembly
    `script-src 'self' 'wasm-unsafe-eval' ${hashes.join(' ')}`,
    // Starlight and Expressive Code set style attributes
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self' data:",
    "connect-src 'self'",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join('; ')
  const headers = (source, values) => ({ source, headers: Object.entries(values).map(([key, value]) => ({ key, value })) })
  return {
    hosting: {
      site: 'multipaas-docs',
      public: 'dist',
      cleanUrls: true,
      trailingSlash: true, // As Astro writes and links the pages
      redirects: [
        { source: '/', destination: '/docs/', type: 302 },
        { source: '/docs/node{,/}', destination: '/node/', type: 302 },
        { source: '/docs/python{,/}', destination: '/python/', type: 302 },
      ],
      headers: [
        headers('**', {
          'Content-Security-Policy': csp,
          'X-Content-Type-Options': 'nosniff',
          'Referrer-Policy': 'strict-origin-when-cross-origin',
          ...(searchEngines ? {} : { 'X-Robots-Tag': 'noindex, nofollow' }),
        }),
        headers('/_docs/**', { 'Cache-Control': 'public, max-age=31536000, immutable' }),
      ],
    },
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const site = join(import.meta.dirname, '..')
  const pages = globSync('**/*.html', { cwd: join(site, 'dist') }).map((f) => readFileSync(join(site, 'dist', f), 'utf8'))
  const hashes = scriptHashes(pages)
  writeFileSync(join(site, 'firebase.json'), JSON.stringify(config(settings, hashes), null, 2) + '\n')
  console.log(`firebase.json: ${hashes.length} inline scripts allowed by hash`)
}
