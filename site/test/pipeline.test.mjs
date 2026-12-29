import assert from 'node:assert/strict'
import test from 'node:test'
import { buildPages } from '../scripts/pipeline.mjs'

const files = {
  'docs/a.md': `# Guide

Read [b](b.md), [a part](b.md#two), [the code](../src/x.py) and [below](#more).

## One

See [two](#two) and [deep](#deep).

### Deep

- first
- Keep it safe. It matters.
- last

## Two

![kept](kept.png) ![gone](gone.png)

Back to [deep](#deep), [one](#one).

## More

\`\`\`json
{"a": 1}
\`\`\`

Drop me, please.
`,
  'docs/b.md': '# B\n\n## Two\n\nText\n\n## Hidden\n\nNo\n',
}
const page = (slug, more) => ({ source: 'docs/a.md', slug, title: slug, description: 'd', ...more })
const all = [
  page('docs/start', { intro: true }),
  page('docs/one', { sections: ['One'] }),
  page('docs/rest', { sections: ['Two', 'More'] }),
  { source: 'docs/b.md', slug: 'node', title: 'b', description: 'd' },
]
const build = (entries, options) => buildPages(entries, (path) => files[path], options)
const text = (made, path) => made.files.get(path)

test('splits a file, drops the H1 and promotes headings', () => {
  const made = build(all)
  assert.deepEqual([...made.files.keys()], ['docs/start.md', 'docs/one.md', 'docs/rest.md', 'node/index.md'])
  assert.match(text(made, 'docs/one.md'), /title: "docs\/one"/)
  assert.doesNotMatch(text(made, 'docs/one.md'), /## One/)
  assert.match(text(made, 'docs/one.md'), /^## Deep$/m)
  assert.match(text(made, 'docs/rest.md'), /^## Two$/m)
  assert.doesNotMatch(text(made, 'docs/start.md'), /# Guide/)
})

test('rewrites links to the page that now has the anchor', () => {
  const made = build(all)
  const start = text(made, 'docs/start.md')
  assert.match(start, /\[b\]\(\/node\/\)/)
  assert.match(start, /\[a part\]\(\/node\/#two\)/)
  assert.match(start, /\[below\]\(\/docs\/rest\/#more\)/)
  assert.match(start, /, the code and/)
  assert.ok(made.unlinked.includes('docs/start: ../src/x.py'))
  const one = text(made, 'docs/one.md')
  assert.match(one, /\[two\]\(\/docs\/rest\/#two\)/)
  assert.match(one, /\[deep\]\(#deep\)/)
  // A heading that became a page's title is that page
  assert.match(text(made, 'docs/rest.md'), /\[deep\]\(\/docs\/one\/#deep\), \[one\]\(\/docs\/one\/\)/)
})

test('an anchor in a part that is not published becomes plain text, and a missing one fails', () => {
  const entries = [page('docs/x', { intro: true })]
  const made = build(entries)
  assert.match(text(made, 'docs/x.md'), /and below\./)
  files['docs/bad.md'] = '# x\n\n[no](#nothing)\n'
  assert.throws(() => build([{ ...page('docs/y'), source: 'docs/bad.md' }]), /no such heading/)
})

test('copies only listed images', () => {
  const made = build(all, { images: ['docs/kept.png'] })
  assert.deepEqual([...made.images], ['docs/kept.png'])
  assert.match(text(made, 'docs/rest.md'), /!\[kept\]\(..\/..\/..\/assets\/generated\/docs\/kept.png\)/)
  assert.doesNotMatch(text(made, 'docs/rest.md'), /gone/)
})

test('replaces, leaves out, makes callouts, folds and names code', () => {
  const made = build([
    page('docs/one', { sections: ['One'], replace: [['It matters.', 'Always.']], asides: [{ starts: 'Keep it safe', type: 'caution' }], details: [] }),
    page('docs/more', { sections: ['More'], intro: true, leaveOut: ['Drop me'], details: ['More'], codeTitles: { '{"a"': 'a.json' } }),
  ])
  assert.match(text(made, 'docs/one.md'), /- first\n\n:::caution\n\nKeep it safe\. Always\.\n\n:::\n\n- last/)
  const more = text(made, 'docs/more.md')
  assert.doesNotMatch(more, /Drop me/)
  assert.match(more, /<details>\n<summary id="more">More<\/summary>[\s\S]*<\/details>/)
  assert.match(more, /```json title="a.json"/)
})

test('anything named that is not there fails the build', () => {
  for (const [more, error] of [
    [{ sections: ['Nope'] }, /no "## Nope"/],
    [{ replace: [['not there', '']] }, /wasn't found/],
    [{ leaveOut: ['## Nope'] }, /no heading to leave out/],
    [{ leaveOut: ['Nope'] }, /nothing to leave out/],
    [{ asides: [{ starts: 'Nope', type: 'note' }] }, /no paragraph or list item/],
    [{ details: ['Nope'] }, /no heading to fold/],
    [{ codeTitles: { nope: 'x' } }, /no code block/],
  ])
    assert.throws(() => build([page('docs/x', more)]), error)
})

test('the real list builds from the repo', async () => {
  const { readFileSync } = await import('node:fs')
  const { pages, links, images } = await import('../pages.mjs')
  const made = buildPages(pages, (path) => readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8'), { links, images })
  assert.equal(made.files.size, pages.length)
})
