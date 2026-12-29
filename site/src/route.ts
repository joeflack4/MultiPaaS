import { defineRouteMiddleware } from '@astrojs/starlight/route-data'

/** `/` belongs to another app, so the title links to the docs' own start. */
export const onRequest = defineRouteMiddleware((context) => {
  context.locals.starlightRoute.siteTitleHref = '/docs/'
})
