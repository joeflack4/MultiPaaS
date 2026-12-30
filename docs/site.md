# The docs website

**Its address:** https://multipaas.jf4.dev/docs/, or [jf4.dev/multipaas-docs](https://jf4.dev/multipaas-docs). The host's own address, https://multipaas-docs.web.app/docs/, works too. Only what is on a list gets there, so that readers find what they need, and nothing about our own accounts and clients.

The Markdown in this repo stays the only source. `site/` turns it into pages: long files are split, links point to the right page, and chosen notes become callouts.

| Address | Holds |
|---|---|
| `/docs/` | Start, the service, operating it |
| `/node/`, `/python/` | One part for each package, with its reference |
| `/` | Goes to `/docs/` for now. It's left free for the public site |

## Change a page

Change the Markdown file here. The site has the change after the next deploy.

**Build and look:** needs Python 3 and npm. The right version of Node for the build comes with `npm ci`.

```bash
cd site
npm ci
npm run dev          # http://localhost:4321/docs/
npm test
npm run check:code   # Compiles every TypeScript example
npm run build        # Also checks links, and that nothing private is in the result
```

## Add a page

1. **Read the file as a stranger would.** Leave out clients, people, our costs, account and project names, live addresses, open security problems and decisions that wait. `security-check.md`, `releasing.md`, `clients.md`, `packages.md` and the pages about Control aren't on the site for that reason.
2. Add an entry to [pages.mjs](../site/pages.mjs), which explains its fields: which headings to take, what to leave out or replace, and what becomes a callout or is folded away.
3. Put its address in `sidebar`, in the same file.
4. `npm run build`. It fails if a heading, a phrase or a link isn't found.

- **Written by hand,** because nothing here says it: the pages in [site/pages](../site/pages). Keep them few.
- **References are made** from the comments of the Node and Python packages, and from `openapi.json`.
- **Examples in TypeScript** can use the names in [code-prelude.d.ts](../site/code-prelude.d.ts) without declaring them.

## What keeps private things off it

- **The list** of pages, and what each leaves out.
- **[forbidden.json](../site/forbidden.json):** addresses, account ids, emails and names that mustn't be in the result.
- **A private list of words** in `~/.config/multipaas/docs-private-words`, on Joe's Mac only. It isn't in this repo or on GitHub, and the build shows only the number of a line that it found. Without the list the build fails.

The checks read the finished site, with its search index. They don't look into pictures, so look at each one yourself.

## Deploy

**Ask Joe first,** as for every deploy of this repo. Then, from the Mac that has the private list, with `gcloud` and `gh` signed in, after a merge:

```bash
cd site && npm run deploy
```

It tests, builds, checks, and puts the result online. Nothing deploys it by itself, and it takes no GitHub minutes.

**Undo:** `npm run undo` goes back to the version before.

**Search engines** are asked to stay away. To let them in, set `searchEngines` to `true` in [settings.mjs](../site/settings.mjs) and deploy.

## Its own address

`multipaas.jf4.dev` is a CNAME record at Namecheap (host `multipaas`, value `multipaas-docs.web.app`), and a custom domain of the Firebase site. The certificate renews by itself. Firebase Hosting can later send `/` and everything else that isn't a page here to the public site's Cloud Run service (`rewrites`), and `/docs`, `/node` and `/python` stay as they are.

## Why this way

Compared on 2026-12-29.

**Framework: [Starlight](https://starlight.astro.build).** Sidebar with groups, search without a server, dark mode, callouts, highlighted code and folded parts are built in. There are plugins for TypeDoc, OpenAPI and broken links, and it's released often.

| Other | Why not |
|---|---|
| VitePress | Close. Its next version is still an alpha, and the references need more work |
| Docusaurus | Heavier, and search is a service or a plugin |
| Fumadocs | Good, but a whole React app to look after |
| MkDocs Material | Ends in May 2027, and it's Python, so TypeScript references are awkward |

**Host: Firebase Hosting.** Our Google Cloud project had it already, so it needs no new account. Free up to 10 GB stored and about 360 MB sent a day, for the whole project. More than that costs money, and there is no fixed stop. It takes a name of our own for free, and can put the public site at the same name.

| Other | Why not |
|---|---|
| Cloudflare Pages | The best free limits. It needs an account, and a stored key for deploys. The first choice if traffic grows |
| GitHub Pages | From a private repo only with a paid plan |
| Read the Docs | Free only for public repos |
| Netlify, Vercel | A new account. Vercel's free plan isn't for commercial use |
| Cloud Run | A server for files that need none |

**One site, not one for each package:** the packages, the service and the agents file explain each other. One search finds all of it, and `/node` and `/python` are still addresses of their own.
