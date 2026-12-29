/** Settings of the docs site. */

export default {
  /** Whether search engines may list the site. It sets the noindex tag, robots.txt and the X-Robots-Tag header. */
  searchEngines: false,
}

/** The site's address. */
export const siteUrl = process.env.DOCS_URL || 'https://multipaas-docs.web.app'
