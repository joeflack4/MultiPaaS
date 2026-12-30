import { existsSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import starlight from '@astrojs/starlight'
import { defineConfig } from 'astro/config'
import starlightLinksValidator from 'starlight-links-validator'
import starlightOpenAPI, { createOpenAPISidebarGroup } from 'starlight-openapi'
import { createStarlightTypeDocPlugin } from 'starlight-typedoc'
import { pages, sidebar as places } from './pages.mjs'
import settings, { siteUrl } from './settings.mjs'

const [typeDoc, nodeReference] = createStarlightTypeDocPlugin()
const httpReference = createOpenAPISidebarGroup()
// Where the Node package is. Set MULTIPAAS_NODE_DIR to read another copy of it
const nodePackage = process.env.MULTIPAAS_NODE_DIR ?? '../packages/node'

// TypeDoc reads its settings from a file, which has to name the package's source
writeFileSync('.typedoc-tsconfig.json', JSON.stringify({
  compilerOptions: {
    target: 'es2023', lib: ['es2023'], module: 'nodenext', types: ['node'], typeRoots: ['./node_modules/@types'],
    strict: true, skipLibCheck: true, noEmit: true,
  },
  include: [`${nodePackage}/src`],
}))

const references = {
  node: () => nodeReference,
  http: () => httpReference,
  python: () => ({ label: 'Reference', collapsed: true, items: [{ autogenerate: { directory: 'python/reference' } }] }),
}

const placed = new Set()
/** An item of `sidebar` in pages.mjs, as Starlight wants it. Groups inside a group start closed. */
const place = (item, depth = 0) => {
  if (item.reference) return references[item.reference]()
  if (item.items) return { label: item.label, collapsed: depth > 0, items: item.items.map((one) => place(one, depth + 1)) }
  if (item.slug) return item
  const page = pages.find((one) => one.slug === item)
  if (!page) throw new Error(`The sidebar has ${item}, and there is no such page in pages.mjs`)
  placed.add(item)
  return { label: page.label ?? page.title, slug: page.slug }
}
const sidebar = places.map((group) => place(group))
for (const { slug } of pages) if (!placed.has(slug)) throw new Error(`The page ${slug} isn't in the sidebar of pages.mjs`)

export default defineConfig({
  site: siteUrl,
  build: { assets: '_docs' },
  trailingSlash: 'always',
  integrations: [
    starlight({
      title: 'MultiPaaS',
      description: 'Run AI agents for your apps, with approvals, cost limits and records.',
      logo: { src: './src/assets/mark.svg', alt: '' },
      favicon: '/_docs/favicon.svg',
      customCss: ['@fontsource-variable/instrument-sans', '@fontsource-variable/jetbrains-mono', './src/styles/theme.css'],
      head: settings.searchEngines ? [] : [{ tag: 'meta', attrs: { name: 'robots', content: 'noindex, nofollow' } }],
      routeMiddleware: './src/route.ts',
      credits: false,
      sidebar,
      expressiveCode: {
        themes: ['github-dark-default', 'github-light-default'],
        styleOverrides: {
          borderRadius: '0.6rem',
          codeFontFamily: 'var(--sl-font-mono)',
          codeFontSize: '0.84rem',
          uiFontFamily: 'var(--sl-font)',
        },
      },
      plugins: [
        typeDoc({
          entryPoints: [`${nodePackage}/src/index.ts`],
          tsconfig: './.typedoc-tsconfig.json',
          output: 'node/reference',
          sidebar: { label: 'Reference', collapsed: true },
          // No "Defined in" links: they would point at one commit
          typeDoc: { disableSources: true, excludeExternals: true, entryFileName: 'index', plugin: [fileURLToPath(new URL('./scripts/typedoc_names.mjs', import.meta.url))] },
        }),
        starlightOpenAPI([{ base: 'docs/service/reference', schema: '../docs/openapi.json', sidebar: { group: httpReference, label: 'HTTP reference' } }]),
        // It doesn't see the HTTP reference's pages, so links to them are checked against what was built
        starlightLinksValidator({
          errorOnRelativeLinks: true,
          exclude: ({ link }) => link.startsWith('/docs/service/reference/') && existsSync(`./dist${link.split('#')[0]}index.html`),
        }),
      ],
    }),
  ],
})
