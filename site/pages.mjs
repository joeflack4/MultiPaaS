/**
 * What the site publishes from the repo. Only what's listed here is published, and the repo's Markdown stays the only source.
 * Read a page before you add it: the site is for readers who don't know us (docs/site.md).
 * One entry is one page. Every name, phrase and replacement has to be found, or the build fails.
 *
 *   source       The file, from the repo's root
 *   slug         The page's address, without slashes at the ends. It starts with docs, node or python. Its place is in `sidebar`
 *   title, description
 *   label        Its name in the sidebar, if not the title
 *   intro        Take the text between the # heading and the first ## heading
 *   sections     The ## headings to take, in this order. Without `intro` and `sections`, the whole file is taken.
 *                A page with one section and no intro uses that heading as its title, and its ### become ##
 *   replace      [[exact text, new text]], applied to the Markdown taken
 *   leaveOut     Headings (with their #), or the first words of a paragraph, list item, code block or table
 *   prepend      Markdown to put at the top
 *   asides       [{ starts, type: note | tip | caution | danger, title? }]: a paragraph or list item becomes a callout
 *   details      Headings (without #) whose section is folded away
 *   codeTitles   { 'first words of a code block': 'file name' }
 */

/**
 * The sidebar. An item is a page's slug, a page of pages/ with its label, a group, or a generated reference.
 * A page that is missing here fails the build.
 */
export const sidebar = [
  {
    label: 'Start',
    items: [{ label: 'Overview', slug: 'docs' }, { label: 'Quick start', slug: 'docs/quick-start' }, 'docs/how-it-works'],
  },
  {
    label: 'Node',
    items: ['node', 'node/client', 'node/tools', 'node/once', { label: 'TypeScript guide', slug: 'node/typescript' }, 'node/changelog', { reference: 'node' }],
  },
  {
    label: 'Python',
    items: ['python', 'python/client', 'python/tools', 'python/once', 'python/engine', 'python/limits', 'python/changelog', { reference: 'python' }],
  },
  {
    label: 'The service',
    items: ['docs/service/requests', 'docs/service/tools', 'docs/service/agents-file', 'docs/service/your-data', 'docs/service/rules', { reference: 'http' }],
  },
  {
    label: 'Operating it',
    items: [
      'docs/operate/settings', 'docs/operate/deleting-runs', 'docs/operate/evaluations',
      { label: 'Metrics and alerts', items: ['docs/operate/metrics', 'docs/operate/alerts', 'docs/operate/opentelemetry'] },
      { label: 'Dashboard', items: ['docs/dashboard', 'docs/dashboard/second-factor', 'docs/dashboard/company-sign-in', 'docs/dashboard/access-reviews'] },
      { label: 'Help assistant', items: ['docs/help', 'docs/help/search', 'docs/help/requests'] },
    ],
  },
]

/** Images that may be published, from the repo's root. Any other image is dropped. */
export const images = []

/** Files that aren't pages here, but whose links should go to one. */
export const links = { 'docs/openapi.json': '/docs/service/reference/' }


const api = { source: 'docs/api.md' }
const node = { source: 'packages/node/README.md' }
const dashboard = { source: 'docs/dashboard.md' }
const company = { source: 'docs/company-sign-in.md' }
const help = { source: 'docs/help.md' }
const python = { source: 'packages/python/README.md' }

export const pages = [
  {
    ...api,
    slug: 'docs/service/requests',
    title: 'Using the service from an app',
    label: 'The app asks',
    description: 'Start a run, follow it, and approve or stop it. Works from any language.',
    intro: true,
    sections: ['The app asks'],
    replace: [[' A complete example without any packages: [the demo shop](../examples/shop/app.mjs).', '']],
    asides: [{ starts: 'Only the app’s server', type: 'caution' }],
  },
  {
    ...api,
    slug: 'docs/service/tools',
    title: 'The service asks back',
    label: 'The service asks back',
    description: 'How the service calls your app’s tools, and what your app has to check.',
    sections: ['The service asks back'],
    asides: [{ starts: 'The facts can change while a run waits', type: 'caution' }],
    codeTitles: { '{"evidence":': 'Answer of the evidence tool' },
  },
  {
    ...api,
    slug: 'docs/service/your-data',
    title: 'Let agents answer from your app’s data',
    label: 'Answers from your data',
    description: 'Offer your data as tools that only read, and show the sources.',
    sections: ['Let agents answer from your app’s data'],
    replace: [[' The [demo shop](../examples/shop/app.mjs) does the same without packages.', '']],
    asides: [{ starts: 'Text in documents is information', type: 'caution' }],
    details: ['And MCP?'],
    codeTitles: { '{\n  "name": "search_documents"': 'agents.json', 'import { createHash }': 'tools.ts' },
  },
  {
    ...api,
    slug: 'docs/service/agents-file',
    title: 'The agents file',
    label: 'The agents file',
    description: 'Each client’s agents: their instructions, tools and rules.',
    sections: ['The agents file'],
    replace: [
      [' ([example](../examples/shop/agents.json))', ''],
      [' CarePath\'s chat does the same.', ''],
      ['\n  ([evals/scope_check.py](../evals/scope_check.py))', ''],
    ],
    codeTitles: { '"scope":': 'agents.json' },
  },
  {
    ...api,
    slug: 'docs/operate/deleting-runs',
    title: 'Deleting runs',
    label: 'Deleting runs',
    description: 'What is deleted, when, and what stays.',
    sections: ['Deleting runs'],
    asides: [{ starts: 'Without them nothing is ever deleted', type: 'note' }],
  },
  {
    ...api,
    slug: 'docs/operate/settings',
    title: 'Settings',
    label: 'Settings',
    description: 'The service’s environment variables.',
    sections: ['Settings'],
    replace: [
      ['A client that is deployed from [its file](clients.md) has these written there, under other names. Otherwise:\n\n', ''],
      [' ([config.py](../agent_service/config.py), and the [limits and model](../packages/python/src/multipaas/engine/settings.py))', ''],
    ],
  },
  {
    source: 'docs/evaluations.md',
    slug: 'docs/operate/evaluations',
    title: 'Evaluations',
    label: 'Evaluations',
    description: 'Run made-up cases through the engine before you change a model, the instructions or a tool.',
    replace: [
      [' ([shop.json](../evals/shop.json))', ''],
      ['evals/shop-mock.json', 'cases.json'], ['evals/shop.json', 'cases.json'], ['examples/shop/agents.json', 'agents.json'],
      ['CI runs the mock set, which shows that the engine and the\nchecks work, not how good a model is.', 'A run with the mock model shows that the engine and the\nchecks work, not how good a model is.'],
      ['We wrote the cases ourselves, so real people\'s messages will be harder.', 'Made-up cases are easier than real people\'s messages.'],
      [' ([at least 20](../evals/shop-labels.json), each', ' (at least 20, each'],
    ],
    asides: [{ starts: 'Expect results, not a path', type: 'tip' }],
    codeTitles: { '{"id": "person-says-no"': 'A case' },
  },
  {
    ...node,
    slug: 'node',
    title: 'multipaas for Node',
    leaveOut: ['Easier to read online'],
    label: 'Overview',
    description: 'Use a MultiPaaS service from a Node app, and offer it your functions as tools.',
    intro: true,
    replace: [
      [' ([why](../../docs/packages.md))', ''],
      ['`npm install` from a Git address doesn\'t work, because the package isn\'t at the top of the repo. What', 'What'],
      ['It isn\'t published. Build a file from this repo, and install that:', 'It isn\'t on npm yet, so `npm install multipaas` doesn\'t work. \n\nThe code is [on GitHub](https://github.com/joeflack4/MultiPaaS). Clone it, build a file from it, and install that:'],
    ],
    sections: ['Install'],
    asides: [
      { starts: 'It needs a running MultiPaaS service', type: 'note' },
      { starts: 'It isn’t on npm', type: 'caution', title: 'Not on npm yet' },
    ],
    codeTitles: { 'cd packages/node': 'Terminal' },
  },
  {
    ...node,
    slug: 'node/client',
    title: 'Use the service',
    label: 'Use the service',
    description: 'Start runs, follow them, and approve or stop them.',
    sections: ['Use the service'],
    codeTitles: { 'import { Client }': 'agents.ts' },
    asides: [{ starts: 'Go by status', type: 'caution' }],
  },
  {
    ...node,
    slug: 'node/tools',
    title: 'Offer tools',
    label: 'Offer tools',
    description: 'Turn your app’s functions into tools that agents can use safely.',
    sections: ['Offer tools'],
    asides: [{ starts: 'Say no with', type: 'tip' }, { starts: 'Put the same limits', type: 'caution' }],
    codeTitles: { 'import express': 'tools.ts' },
  },
  {
    ...node,
    slug: 'node/once',
    title: 'Never make a change twice',
    label: 'Never twice',
    description: 'How `once` keeps a repeated change from running again.',
    sections: ['Never make a change twice'],
    replace: [[' See the comments in [once.ts](src/once.ts).', '']],
    asides: [{ starts: 'Use that connection for the change', type: 'caution' }, { starts: 'memoryOnce()', type: 'danger' }],
    codeTitles: { 'CREATE TABLE': 'multipaas_once.sql' },
  },
  {
    ...python,
    slug: 'python',
    title: 'multipaas for Python',
    leaveOut: ['Easier to read online'],
    label: 'Overview',
    description: 'Use a MultiPaaS service from a Python app, or run the engine inside it.',
    intro: true,
    replace: [
      ['Use a [MultiPaaS service](../../README.md)', 'Use a MultiPaaS service'],
      ['\nIt isn\'t published yet, so install it from this repo:', '\n\nIt isn\'t on PyPI yet, so `pip install multipaas` doesn\'t work. \n\nThe code is [on GitHub](https://github.com/joeflack4/MultiPaaS). Clone it, and install it from there:'],
      ['   # or: pip install "git+https://github.com/joeflack4/MultiPaaS.git#subdirectory=packages/python"', ''],
    ],
    asides: [{ starts: 'It isn’t on PyPI yet', type: 'caution', title: 'Not on PyPI yet' }],
    codeTitles: { 'pip install': 'Terminal' },
  },
  {
    ...python,
    slug: 'python/client',
    title: 'Ask the service',
    label: 'Ask the service',
    description: 'Client and AsyncClient: runs, the dashboard, alerts and the help assistant.',
    sections: ['Ask the service'],
    codeTitles: { 'from multipaas import Client': 'agents.py' },
  },
  {
    ...python,
    slug: 'python/tools',
    title: 'Offer tools',
    label: 'Offer tools',
    description: 'Register your functions as tools, and give the service one route.',
    sections: ['Offer tools'],
    replace: [['\n  [The example](example/app.py) stops reading there.', '']],
    codeTitles: { 'from multipaas import Refused': 'tools.py', '@app.post': 'app.py' },
  },
  {
    ...python,
    slug: 'python/once',
    title: 'Never make a change twice',
    label: 'Never twice',
    description: 'How a change and its key are saved together.',
    sections: ['Never make a change twice'],
    asides: [{ starts: 'A change and its key belong', type: 'caution' }],
    codeTitles: { 'CREATE TABLE': 'multipaas_once.sql' },
  },
  {
    ...python,
    slug: 'python/engine',
    title: 'Without the service',
    label: 'Without the service',
    description: 'Run the engine inside your app, with the same rules, approvals and limits.',
    sections: ['Without the service'],
    leaveOut: ['The example runs like this'],
  },
  {
    ...python,
    slug: 'python/limits',
    title: 'What the package can\'t protect',
    label: 'What it can\'t protect',
    description: 'The package runs in your app, so some of the safety is up to you.',
    sections: ['What the package can\'t protect'],
  },
  {
    source: 'packages/node/CHANGELOG.md',
    slug: 'node/changelog',
    title: 'Changelog',
    description: 'What changed in each version of the Node package.',
  },
  {
    source: 'packages/python/CHANGELOG.md',
    slug: 'python/changelog',
    title: 'Changelog',
    description: 'What changed in each version of the Python package.',
  },
  {
    source: 'docs/design.md',
    slug: 'docs/how-it-works',
    title: 'How it works',
    description: 'Which part does what: your app, the service and the model.',
    sections: ['The parts'],
    leaveOut: ['Every run records its client', 'Where the code is'],
  },
  {
    source: 'docs/customizing.md',
    slug: 'docs/service/rules',
    title: 'Rules of your own',
    description: 'Code on the service that makes the use of a tool stricter, such as a highest amount.',
    sections: ['Level 3: own rules'],
    leaveOut: ['Not yet: evaluations run'],
    replace: [
      ['- A rule returns nothing', 'This `refund_order` has an `amount` in its parameters. Set `AGENTS_EXTENSION` to the file\'s path, and start the service again.\n\n- A rule returns nothing'],
      ['**The node doesn\'t start', '**The service doesn\'t start'],
      ['everything that the node can reach', 'everything that the service can reach'],
      [' So for a client whose node we host, their file is reviewed like our own code, comes through a pull request, and is never uploaded in a form.', ' So review it like the rest of your code.'],
    ],
    asides: [{ starts: 'The file runs with everything', type: 'danger' }, { starts: 'It can only make things stricter', type: 'note' }],
  },
  {
    source: 'docs/metrics.md',
    slug: 'docs/operate/metrics',
    title: 'Metrics',
    description: 'What is measured, what each number means, what is good enough, and what to do when it isn’t.',
    intro: true,
    sections: ['How it works', 'The metrics'],
    replace: [
      ['\n(`packages/python/src/multipaas/engine/`), so', ', so'],
      [' ([facts.py](../packages/python/src/multipaas/engine/facts.py))', ''],
      [' ([report.py](../packages/python/src/multipaas/engine/report.py))', ''],
      ['It needs a way to tell us first (an issue)', 'There is no way to report it yet'],
      ['See which tool below, and look', 'See on the dashboard which tool it is, and look'],
      ['See which agent and model below', 'See on the dashboard which agent and model'],
      ['The list shows which rule', 'The dashboard shows which rule'],
      ['say more at our volume', 'say more with few runs'],
      ['With a few runs an hour, one failure', 'With few runs, one failure'],
      ['tell the people who look after MultiPaaS', 'tell whoever runs the service'],
      ['<!-- made by scripts/write_metrics.py -->\n\n', ''],
      ['\n\n<!-- end -->', ''],
    ],
    leaveOut: ['Status of the numbers'],
    asides: [{ starts: 'No text.', type: 'note' }],
    details: ['Left out, and why'],
  },
  {
    source: 'docs/metrics.md',
    slug: 'docs/operate/alerts',
    title: 'Alerts sent to you',
    label: 'Alerts',
    description: 'Send new alerts to a chat, a phone or a program of yours.',
    sections: ['Alerts sent to you'],
    asides: [{ starts: 'The address is a secret', type: 'caution' }],
    codeTitles: { 'AGENTS_ALERT_URL': 'Settings' },
  },
  {
    source: 'docs/metrics.md',
    slug: 'docs/operate/opentelemetry',
    title: 'Send it to your own tools',
    label: 'OpenTelemetry',
    description: 'Traces and metrics of each run, with OpenTelemetry’s protocol.',
    sections: ['Send it to your own tools'],
    codeTitles: { 'AGENTS_OTEL_ENDPOINT': 'Settings' },
  },
  {
    ...dashboard,
    slug: 'docs/dashboard',
    title: 'The dashboard',
    label: 'Overview',
    description: 'Pages for people: is it healthy, is it doing its job, what needs a person, and what does it cost.',
    intro: true,
    sections: ['Switch it on', 'Roles', 'Pausing and stricter tools', 'From the client\'s own app', 'How it\'s protected'],
    replace: [
      ['| People, roles, and the connection to MultiPaaS Control |', '| People and roles |'],
      ['so a change made with the database\'s own password shows. It can\'t show that the\n  last lines were cut off.', 'so a line that was changed later shows. Keep backups too: the record alone\n  doesn\'t prove that its newest lines are all there.'],
    ],
    leaveOut: [
      'We have no account of our own', 'For a copy that is online already', 'Use a newer image', 'The database only gets new tables', 'Runs from before are counted',
      'To go back:', 'To switch it off: remove the address', 'An owner is both super user',
    ],
    asides: [{ starts: 'Only for the client’s own staff', type: 'caution' }, { starts: 'The server checks each request', type: 'note' }],
    codeTitles: { 'AGENTS_DATABASE_URL=': 'Terminal' },
  },
  {
    ...dashboard,
    slug: 'docs/dashboard/second-factor',
    title: 'A second factor',
    description: 'A 6-digit code from an authenticator app, besides the password.',
    sections: ['A second factor'],
    replace: [['**Codes have the same limits as passwords,**', '**Codes from the app have the same limits as passwords,**'], [' Recovery codes have no limit from everywhere together, only at each address: they can\'t be\n  guessed, and whoever has the password could otherwise keep the person out of them.', '']],
    leaveOut: ['An owner can become somebody else', 'MultiPaaS Control has its own keys', 'After a restore', 'Going back to an older image'],
    asides: [{ starts: 'A wrong code means', type: 'caution' }, { starts: 'Keep it where the other secrets are', type: 'caution' }],
  },
  {
    ...company,
    slug: 'docs/dashboard/company-sign-in',
    title: 'Sign in with a company account',
    label: 'Company sign-in',
    description: 'OpenID Connect or SAML, with roles from the company’s own groups.',
    intro: true,
    sections: ['Switch it on', 'Who gets in, and as what', 'Nobody gets locked out', 'New keys and certificates', 'What is checked'],
    replace: [[', such as [this one](../examples/company/company.json),', ''], [' In a [client\'s file](clients.md) that is `dashboard.company`.', '']],
    leaveOut: ['sequenceDiagram', 'Try it on this computer'],
    asides: [{ starts: 'There is always an owner with a password', type: 'tip' }, { starts: 'No group that is named', type: 'note' }],
    codeTitles: { '{\n  "company"': 'company.json' },
  },
  {
    ...company,
    slug: 'docs/dashboard/access-reviews',
    title: 'Access reviews',
    description: 'Each quarter an owner confirms or removes everybody who may get in.',
    sections: ['Access reviews'],
    replace: [
      [' (`dashboard.reviews` in a client\'s file)', ''],
      ['**With both OpenID Connect and SAML, one person can be two owners here,** and could confirm the one as the other. Use one of them if that matters. The record shows both.', '**Use OpenID Connect or SAML, and not both, if you rely on these reviews:** a person who uses each counts as two people.'],
      ['is in the record, which can\'t be changed unseen.', 'is in the record.'],
    ],
  },
  {
    ...help,
    slug: 'docs/help',
    title: 'The help assistant',
    label: 'Overview',
    description: 'A support copilot that answers from your app’s own documentation, with links to its sources.',
    intro: true,
    sections: ['What an app does', 'Answers', 'The help file', 'Settings', 'The pages'],
    replace: [
      ['Every app uses the same code: the search, the answers, the robot at the bottom right,\nthe desk for the support team and the evaluations. An app', 'It has the search, the answers, the robot at the bottom right,\nthe desk for the support team and the evaluations. An app'],
      ['Speech Craft', 'Block Garden'],
      ['in its node\'s image', 'in the service\'s image'],
    ],
    asides: [{ starts: 'An answer without a source isn’t accepted', type: 'note' }],
    codeTitles: { '{\n  "app"': 'help.json' },
  },
  {
    ...help,
    slug: 'docs/help/search',
    title: 'How the help assistant searches',
    label: 'Documents and search',
    description: 'Where the documents are kept, and how the best passages are found.',
    sections: ['The documents'],
    replace: [[' ([measured](#measured))', ''], [' This is the one place where the service touches an app\'s database: the documentation is public text, and\none well-tested copy of the search is worth more than one in each app.', '']],
  },
  {
    ...help,
    slug: 'docs/help/requests',
    title: 'Requests of the help assistant',
    label: 'Requests',
    description: 'What the app passes on, and what comes back.',
    sections: ['Requests'],
  },
]
