import settings, { siteUrl } from '../../settings.mjs'

// Crawlers may always read the pages: one that mustn't could never see that they say noindex
export const GET = () =>
  new Response(`User-agent: *\nAllow: /\n${settings.searchEngines ? `Sitemap: ${new URL('/sitemap-index.xml', siteUrl)}\n` : ''}`)
