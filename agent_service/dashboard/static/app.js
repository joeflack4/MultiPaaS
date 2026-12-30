import {
  BUTTON_ROW, BOX, CALM, CARD, CHECK, CHECKBOX, CHIP, CHIPS, DASH, ERROR, FIELD, FIELD_NAME, FILTERS, FLASH, HINT, INPUT, ITEMS, LABEL, LINE, NARROW, SELECT,
  amount, badge, btn, button, card, columnChart, count, duration, empty, h, hideTooltip, icon, input, link, money, pairs, pct, select, shownValue, table, words,
} from './charts.js';
import { reviewBanner, reviewsPage } from './reviews.js';

const app = document.getElementById('app');
const live = document.getElementById('live');

let me = null;
let main = null;
let catalog = null;
let generation = 0;
let shownPath = null;
let lastUsed = Date.now();
let invitation = null;
let flash = null;
let flashWarns = false;
let openedRun = null;

// ---- Elements

const announce = (words) => { live.textContent = ''; setTimeout(() => { live.textContent = words; }, 50); };
const notify = (words, warns = false) => { flash = words; flashWarns = warns; announce(words); };

function errorAt(node, message) {
  const holder = node.closest('.actions, form') || node.parentElement;
  holder.parentElement.querySelectorAll(':scope > .error').forEach((old) => old.remove());
  holder.after(h('p', { class: ERROR, role: 'alert' }, icon('bad'), message));
}

async function attempt(node, work) {
  node.disabled = true;
  try {
    await work();
  } catch (error) {
    if (!(error instanceof SignedOut)) errorAt(node, error.message);
  } finally {
    node.disabled = false;
  }
}

function confirmButton(label, question, work, tone = 'plain', key = undefined, more = '') {
  let armed = 0;
  let timer = null;
  const node = h('button', { type: 'button', class: `${btn(tone)} ${more}`, key }, label);
  const disarm = () => {
    armed = 0;
    clearTimeout(timer);
    node.textContent = label;
    delete node.dataset.armed;
  };
  node.addEventListener('click', () => {
    if (!armed) {
      armed = Date.now();
      node.textContent = question;
      node.dataset.armed = '1';
      node.focus();
      announce(`${question} Press again to confirm.`);
      timer = setTimeout(disarm, 10000);
    } else if (Date.now() - armed > 400) {
      disarm();
      attempt(node, work);
    }
  });
  node.addEventListener('blur', disarm);
  node.addEventListener('keydown', (event) => { if (event.key === 'Escape') disarm(); });
  return node;
}

function form(fields, submitWords, work, props) {
  const submit = h('button', { type: 'submit', class: btn('primary') }, submitWords);
  return h('form', {
    ...props,
    class: `[&>label]:mb-2.5 [&>p]:mb-2.5 ${props?.class || ''}`,
    onsubmit: (event) => {
      event.preventDefault();
      attempt(submit, () => work(event.target));
    },
  }, fields, h('div', { class: BUTTON_ROW }, submit));
}

// ---- Words and numbers

// The server leaves out what the client doesn't see. A page then leaves out its place too
const has = (value) => value !== undefined;
const cells = (...all) => all.filter(has); // Of a row, and of the names above it
const only = (value, make) => (has(value) ? make(value) : undefined);

const short = (id) => id.slice(0, 8);

// Somebody from the company: their name there, and as much of the rest as tells two apart
const companyName = (name) => name.replace(/^company:(.*)-([0-9a-f]{16})$/, (_, plain, rest) => `${plain} (${rest.slice(0, 4)})`);
const elsewhere = (name) => /^(app|company):/.test(name); // They have no password here

function person(by) {
  if (!by) return null;
  if (by.startsWith('company:')) return companyName(by);
  if (by === 'company') return 'The company\u2019s sign-in';
  if (by.startsWith('control:')) return `${by.slice('control:'.length)} (Control)`;
  return by === 'node-manager' ? 'MultiPaaS Control' : by.replace(/^dashboard:/, '');
}

const ENDINGS = {
  confirmed: ['Done and confirmed', 'good', 'good'],
  unchecked: ['Said done, not checked', 'neutral', 'few'],
  handed_over: ['Handed over to a person', 'neutral', 'ok'],
  off_topic: ['Didn\u2019t belong here', 'neutral', 'ok'],
  failed: ['Failed', 'bad', 'bad'],
  stopped: ['Stopped', 'neutral', 'stop'],
  running: ['Working', 'neutral', 'wait'],
  waiting_for_approval: ['Waiting for a person', 'warn', 'wait'],
};
const ENDED = ['confirmed', 'unchecked', 'handed_over', 'off_topic', 'failed', 'stopped'];
const COLORS = { confirmed: 's1', unchecked: 's2', handed_over: 's3', off_topic: 's4', failed: 's5', stopped: 's0' };
const WHY = {
  limit_model_calls: 'Reached its limit of model calls', limit_run_cost: 'Reached the cost limit of a run', limit_day_cost: 'Reached today\u2019s cost limit',
  model_down: 'The model couldn\u2019t be reached', model_unusable: 'The model\u2019s answers couldn\u2019t be used', service_error: 'Something went wrong in the service',
  cut_off: 'The service stopped while it worked', agent_gone: 'The agent doesn\u2019t exist any more', stopped_by_person: 'A person stopped it', paused: 'The agent was paused', other: 'Another reason',
};
const VERDICTS = { good: ['good', 'good', 'Good'], ok: ['neutral', 'ok', 'Acceptable'], bad: ['bad', 'bad', 'Not good enough'], few: ['neutral', 'few', 'Too few to say'] };
const USE_ENDS = {
  ok: 'worked', error: 'ended in an error', no_answer: 'got no answer', unknown: 'change unknown', allowed: 'allowed', already_done: 'already done',
  wrong_arguments: 'wrong arguments', switched_off: 'switched off', person_said_no: 'a person said no', repeated: 'asked twice', evidence_unknown: 'evidence not checked',
  evidence_missing: 'facts didn\u2019t support it', app_rule: 'refused by a rule of the app', earlier_unknown: 'earlier try unknown', app_refused: 'the app refused it', other: 'other',
};
const MODES = { on: 'On', ask: 'A person is asked first', off: 'Off' };

const endingBadge = (ending) => {
  const [name, tone, glyph] = ENDINGS[ending] || [words(ending), 'neutral', 'ok'];
  return badge(tone, glyph, name);
};
const verdictBadge = (verdict) => (VERDICTS[verdict] ? badge(...VERDICTS[verdict]) : null);

function when(at) {
  if (!at) return DASH;
  const date = new Date(at);
  const now = new Date();
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  const day = date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: date.getFullYear() === now.getFullYear() ? undefined : 'numeric' });
  return h('time', { datetime: at, title: date.toLocaleString('en-GB', { dateStyle: 'full', timeStyle: 'long' }) },
    date.toDateString() === now.toDateString() ? `today ${time}` : `${day}, ${time}`);
}

const since = (at) => duration(Math.round(Math.max(0, (Date.now() - new Date(at)) / 1000)));

function range(one) {
  if (one.low === undefined || one.low === null) return null;
  if (!one.n) return 'No cases yet';
  return `${one.hits} of ${one.n}, likely ${Math.round(one.low * 100)} to ${Math.round(one.high * 100)}\u00a0%`;
}

function limit(metric, value) {
  if (metric.unit === 'rate') return `${Number((value * 100).toFixed(1))}\u00a0%`;
  return amount(value, metric.unit);
}

function goodEnough(metric) {
  if (!metric.better || metric.acceptable === null || metric.target === null) return 'No good or bad side by itself';
  const side = metric.better === 'higher' ? 'at least' : 'at most';
  if (metric.acceptable === metric.target) return `${side} ${limit(metric, metric.target)}`;
  return `${side} ${limit(metric, metric.acceptable)}, better ${limit(metric, metric.target)}`;
}

// ---- The server

class SignedOut extends Error {}

let refreshing = false; // The page asks by itself, which doesn't count as use

async function api(path, body) {
  let response;
  const as = me ? { 'X-As': me.visitor ? 'visitor' : 'person' } : {}; // Another tab may have signed in or out since
  try {
    response = await fetch(`api/${path}`, body === undefined ? { headers: refreshing ? { ...as, 'X-Refresh': '1' } : as } : { method: 'POST', headers: { ...as, 'X-Dashboard': '1', 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch {
    throw new Error('The service can\u2019t be reached. Check the connection, then try again');
  }
  const data = await response.json().catch(() => ({}));
  if (data.setup && response.status === 403) { // A second factor is needed now, such as after a role grew
    await start();
    throw new SignedOut();
  }
  if (response.status === 401) {
    showSignIn();
    throw new SignedOut();
  }
  if (!response.ok) {
    const fields = data.fields ? ` (${data.fields.join(', ')})` : '';
    throw new Error(`${data.error || 'Something went wrong'}${fields}`);
  }
  return data;
}

const can = (right) => me.rights.includes(right);

// ---- Routes

const PAGES = [
  ['', 'Overview'], ['metrics', 'Metrics'], ['waiting', 'Reviews needed'], ['runs', 'Runs'], ['agents', 'Agents'], ['evaluations', 'Evaluations'],
  ['people', 'People', 'people'], ['reviews', 'Access review', 'people'], ['record', 'Record', 'record'], ['node', 'MultiPaaS Control', 'record'],
];

function address() {
  const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
  const [page = '', id] = path.split('/');
  return { page, id, query: new URLSearchParams(query) };
}

function hrefWith(changes) {
  const [path, query] = location.hash.split('?');
  const next = new URLSearchParams(query);
  for (const [name, value] of Object.entries(changes)) {
    if (value === '' || value === null) next.delete(name);
    else next.set(name, value);
  }
  const rest = next.toString();
  return `${path || '#/'}${rest ? `?${rest}` : ''}`;
}

const go = (changes) => { location.hash = hrefWith(changes); };

async function render({ quiet = false } = {}) {
  if (!me) return;
  if (address().page === 'sign-in') {
    if (me.visitor) {
      showSignIn();
      return;
    }
    history.replaceState(null, '', '#/'); // Signed in now
  }
  const own = ++generation;
  const { page, id, query } = address();
  const path = `${page}/${id || ''}`;
  const moved = shownPath !== null && shownPath !== path;
  if (moved) {
    invitation = null;
    openedRun = null;
  }
  if (shownPath !== path && !quiet) main.replaceChildren(empty('Loading'));
  main.classList.add('loading');
  markNav(page);
  freshBell();
  let view;
  try {
    [view] = await Promise.all([(VIEWS[page] || VIEWS.missing)(query, id), freshReview()]);
  } catch (error) {
    if (error instanceof SignedOut || own !== generation) return;
    if (quiet) {
      main.classList.remove('loading');
      main.querySelector('.stale')?.removeAttribute('hidden');
      return;
    }
    view = ['Something went wrong', h('p', { class: ERROR, role: 'alert' }, icon('bad'), error.message), button('Try again', () => render(), { class: `${btn()} mt-2.5` })];
  }
  if (own !== generation || !me) return;
  put(view, moved);
  shownPath = path;
}

function put([title, ...content], moved) {
  const open = new Set([...main.querySelectorAll('details[data-key][open]')].map((one) => one.dataset.key));
  const active = main.contains(document.activeElement) ? document.activeElement : null;
  const key = active?.dataset.key;
  hideTooltip();
  const head = h('h1', { tabindex: -1 }, title);
  const notice = flash ? h('p', { class: `${FLASH} ${flashWarns ? 'border-warn-mark' : 'border-good'}`, role: 'status' }, icon(flashWarns ? 'warning' : 'good'), flash) : null;
  const reminder = address().page === 'reviews' ? null : reviewBanner(me.review); // That page says it itself
  main.replaceChildren(...[reminder, head, notice, ...content].flat(Infinity).filter(Boolean));
  main.classList.remove('loading');
  document.title = `${title} - MultiPaaS`;
  main.querySelectorAll('details[data-key]').forEach((one) => { if (open.has(one.dataset.key)) one.open = true; });
  if (moved) {
    window.scrollTo(0, 0);
    head.focus({ preventScroll: true });
  } else if (active) {
    const again = active.isConnected ? active : key && main.querySelector(`[data-key="${CSS.escape(key)}"]`);
    again?.focus({ preventScroll: true });
  }
}

// Something that a refresh would lose
const busy = () => main.querySelector('[data-armed], [data-dirty], button:disabled') || ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName);

setInterval(() => {
  if (!me || document.visibilityState !== 'visible') return;
  const { page } = address();
  const onScreen = (page === '' || page === 'waiting') && !busy(); // Elsewhere only the bell is kept current
  // Without this, refreshing would keep a sign-in alive on a screen that nobody uses
  if (Date.now() - lastUsed > me.idle_minutes * 60000) return;
  refreshing = true;
  (onScreen ? render({ quiet: true }) : freshBell()).finally(() => { refreshing = false; });
}, 30000);
for (const kind of ['pointerdown', 'keydown', 'scroll']) window.addEventListener(kind, () => { lastUsed = Date.now(); }, { passive: true });

// ---- The frame around the pages

function markNav(page) {
  app.querySelectorAll('nav a[data-page]').forEach((one) => {
    if (one.dataset.page === page) one.setAttribute('aria-current', 'page');
    else one.removeAttribute('aria-current');
  });
  app.querySelector('.side')?.classList.remove('open');
  app.querySelector('.menu-button')?.setAttribute('aria-expanded', 'false');
  app.querySelector('.own')?.removeAttribute('open');
}

// The bell counts what waits for a decision. Finished runs that somebody could rate aren't urgent, so they don't count
let bellAsked = 0;
async function freshBell() {
  const own = ++bellAsked;
  const bell = app.querySelector('.bell');
  try {
    const { waiting } = await api('waiting');
    if (own !== bellAsked || !bell) return;
    bell.setAttribute('aria-label', waiting ? `Reviews needed: ${waiting}` : 'Reviews needed: none');
    const number = bell.querySelector('.number');
    number.textContent = waiting > 99 ? '99+' : String(waiting);
    number.hidden = !waiting;
  } catch { /* It keeps the last number. The page itself says if the service can't be reached */ }
}

const signOutButton = (classes) => button('Sign out', (event) => attempt(event.target, async () => {
  await api('sign-out', {});
  history.replaceState(null, '', location.pathname);
  flash = null;
  signedOut = true;
  entrance('Signed out'); // Nothing of theirs stays on the screen, whatever happens next
  if ((await hello.catch(() => ({}))).visitors) await start().catch(() => showSignIn()); // Back to looking around
  else showSignIn();
}), { class: classes });

// A line of the list of pages, and of one's own menu
const NAV_ITEM = 'flex items-center min-h-[42px] py-1.5 px-2.5 rounded-lg text-text no-underline';
const NAV_PAGE = `${NAV_ITEM} gap-2.5 hover:bg-wash aria-[current]:bg-wash aria-[current]:font-bold aria-[current]:shadow-[inset_3px_0_0_var(--color-accent)] [&_.icon]:size-[18px] [&_.icon]:basis-[18px] [&_.icon]:stroke-[1.5] [&_.icon]:text-soft aria-[current]:[&_.icon]:text-accent`;

function frame() {
  const side = h('header', { class: 'side group/side bg-surface border-b border-line lg:sticky lg:top-0 lg:flex-[0_0_220px] lg:h-screen lg:overflow-y-auto lg:border-b-0 lg:border-r' });
  const toggle = button('Menu', () => toggle.setAttribute('aria-expanded', String(side.classList.toggle('open'))), { class: `menu-button ${btn()} lg:hidden`, 'aria-expanded': 'false', 'aria-controls': 'nav' });
  const own = h('details', { class: 'own group/own mt-2.5 border-t border-line pt-1.5' },
    h('summary', { class: `${NAV_ITEM} gap-2 font-semibold after:content-['▾'] after:ml-auto group-open/own:after:content-['▴']` },
      h('span', {}, person(me.name)), h('small', { class: 'inline font-normal' }, words(me.role))),
    h('div', {}, elsewhere(me.name) ? null : link('#/password', 'Change password', { class: `${NAV_ITEM} hover:bg-wash` }), me.factor ? link('#/factor', 'Second factor', { class: `${NAV_ITEM} hover:bg-wash` }) : null,
      signOutButton(`${NAV_ITEM} w-full justify-start border-0 bg-transparent cursor-pointer disabled:opacity-55 disabled:cursor-wait`)));
  side.append(
    h('div', { class: 'flex items-center justify-between gap-3 py-2 px-4 lg:py-4 lg:px-[18px]' }, h('p', { class: 'm-0 leading-[1.25]' }, h('strong', {}, 'MultiPaaS'), h('small', {}, me.client)), toggle),
    h('div', { class: 'hidden pt-0 px-2 pb-2.5 group-[.open]/side:block lg:block', id: 'nav' },
      h('nav', { 'aria-label': 'Pages' }, h('ul', { class: 'list-none m-0 p-0' }, PAGES.filter(([page, , right]) => (!right || can(right)) && (page !== 'reviews' || me.review !== undefined))
        .map(([page, name]) => h('li', {}, link(`#/${page}`, [icon(page || 'overview'), name], { 'data-page': page, class: NAV_PAGE }))))),
      me.visitor ? null : own));
  main = h('main', { id: 'main', class: 'w-full max-w-[1120px] min-w-0 pt-5 px-4 pb-[60px] lg:my-0 lg:mx-auto lg:pt-7 lg:px-8 lg:pb-20 [&.loading>:not(h1)]:opacity-65' });
  const top = h('div', { class: 'flex items-center justify-end gap-3 pt-2.5 px-4 lg:pt-3.5 lg:px-6' },
    link('#/waiting', [icon('bell'), h('span', { class: 'number absolute -top-[7px] -right-[7px] min-w-5 h-5 py-0 px-[5px] rounded-full bg-badge text-[#ffffff] text-[0.75rem] font-bold leading-5 text-center', 'aria-hidden': 'true', hidden: true })], {
      class: 'bell relative inline-flex items-center justify-center flex-[0_0_40px] h-10 border border-line rounded-lg bg-surface text-text hover:border-text [&_.icon]:size-5 [&_.icon]:basis-5 [&_.icon]:stroke-[1.5]', 'aria-label': 'Reviews needed', title: 'Reviews needed',
    }),
    h('span', { class: 'text-soft font-semibold min-w-0 overflow-hidden text-ellipsis whitespace-nowrap' }, person(me.name)),
    me.visitor ? link('#/sign-in', 'Sign in', { class: btn('primary') }) : null);
  const skip = (event) => { event.preventDefault(); main.querySelector('h1')?.focus(); };
  app.replaceChildren(h('a', { class: 'absolute -left-[9999px] focus:left-2 focus:top-2 focus:z-5 focus:bg-surface focus:p-2.5', href: '#main', onclick: skip }, 'Skip to the page'),
    h('div', { class: 'flex flex-col lg:flex-row lg:items-start' }, side, h('div', { class: 'min-w-0 lg:flex-1' }, top, main)));
}

async function start() {
  const before = me;
  me = null; // Whoever it was, ask anew
  try {
    me = await api('me');
  } catch (error) {
    if (!(error instanceof SignedOut)) me = before; // The page that is open goes on working
    throw error;
  }
  if (me.factor?.setup) {
    showSetUp();
    return;
  }
  catalog = null;
  shownPath = null;
  invitation = null;
  openedRun = null;
  frame();
  await render();
}

// ---- Before signing in

function entrance(title, ...content) {
  me = null;
  generation++;
  hideTooltip();
  const head = h('h1', { tabindex: -1 }, title);
  app.replaceChildren(h('main', { class: 'entrance max-w-[420px] my-0 mx-auto py-10 px-4 [&_.primary]:w-full [&_form_.actions>*]:flex-1' },
    h('p', { class: 'font-bold text-center text-soft' }, 'MultiPaaS'), card(head, ...content)));
  document.title = `${title} - MultiPaaS`;
}

let hello = Promise.resolve({}); // What the server says to everybody
let signedOut = false; // By hand, on this page. Then the company asks who it is, and doesn't let the last person in again unseen

const COMPANY_SAYS = {
  'no-group': (name) => `${name} knows you, but none of your groups there opens this dashboard. Ask your IT to add you to one.`,
  off: () => 'An owner of this dashboard switched you off. Ask them if that is wrong.',
  'begin-here': (name) => `Begin here: choose \u201cSign in with ${name}\u201d. An older try has run out or was used already.`,
  unreachable: (name) => `The sign-in of ${name} didn\u2019t answer. Try again in a minute.`,
  refused: (name) => `The answer from ${name} wasn\u2019t accepted, so you aren\u2019t signed in. Try again. If it stays like this, tell an owner.`,
};

function companyWays({ name, ways }) {
  const kinds = { oidc: 'OpenID Connect', saml: 'SAML' };
  return h('div', { class: 'ways grid gap-2.5 my-3.5' }, ways.map((way) => button(ways.length > 1 ? `Sign in with ${name} (${kinds[way]})` : `Sign in with ${name}`, (event) => attempt(event.target, async () => {
    const slow = setTimeout(() => { event.target.textContent = `Waiting for ${name}\u2026`; announce(`Waiting for ${name}`); }, 1500);
    const label = event.target.textContent;
    try {
      location.assign((await api('company/start', { way, again: signedOut })).url);
    } catch (error) {
      event.target.textContent = label;
      throw error;
    } finally {
      clearTimeout(slow);
    }
    await new Promise((done) => { setTimeout(done, 5000); }); // The page is about to go. Nobody should press twice
  }), { class: btn('primary') })));
}

// The company's part comes first, where there is one. A word after #company= says why somebody came back without being let in
async function showSignIn(why = '') {
  if (app.querySelector('.sign-in, .join')) return;
  showPassword();
  const { company, visitors } = await hello.catch(() => ({}));
  const box = app.querySelector('.sign-in');
  if (visitors && box) app.querySelector('.entrance').append(h('p', { class: 'text-center' }, button('Look around without signing in', (event) => attempt(event.target, lookAround), { class: btn('quiet') })));
  if (!company || !box) return;
  const says = COMPANY_SAYS[why];
  if (why === 'no-group' || why === 'off') signedOut = true; // So that somebody else can try, or the same person with another account
  const own = h('details', { class: 'border-t border-line pt-1.5 [&_.primary]:bg-transparent [&_.primary]:text-text [&_.primary]:border-line [&_.primary:hover]:border-text', open: false }, h('summary', {}, company.only_owners ? 'Owners: sign in with a password' : 'Sign in with a password'));
  const hint = box.nextElementSibling;
  box.before(...[says ? h('p', { class: ERROR, role: 'alert' }, icon('bad'), says(company.name)) : null, companyWays(company), own].filter(Boolean));
  own.append(box, hint);
  app.querySelector('.ways button').focus();
}

async function lookAround() {
  history.replaceState(null, '', '#/');
  await start();
}

function showPassword() {
  entrance('Sign in', form([
    input('Name', { name: 'name', autocomplete: 'username', required: true, maxlength: 40, autocapitalize: 'none', spellcheck: 'false' }),
    input('Password', { name: 'password', type: 'password', autocomplete: 'current-password', required: true, maxlength: 200 }),
  ], 'Sign in', async (node) => {
    await signedIn(await api('sign-in', { name: node.elements.name.value.trim(), password: node.elements.password.value }));
  }, { class: 'sign-in' }), h('p', { class: HINT }, 'Forgot your password? Ask an owner for a new invitation.'));
  app.querySelector('input').focus();
}

function newPasswordFields() {
  return [
    input('New password', { name: 'password', type: 'password', autocomplete: 'new-password', required: true, minlength: 12, maxlength: 200 }),
    input('The same once more', { name: 'again', type: 'password', autocomplete: 'new-password', required: true, maxlength: 200 }),
    h('p', { class: HINT }, '12 characters or more. A few unrelated words work well.'),
  ];
}

function chosen(node) {
  const { password, again } = node.elements;
  if (password.value !== again.value) throw new Error('The two passwords differ');
  return password.value;
}

function showJoin(invite) {
  entrance('Choose your password', h('p', {}, 'You were invited to this dashboard.'), form(newPasswordFields(), 'Save and sign in', async (node) => {
    const answer = await api('join', { invite, password: chosen(node) });
    history.replaceState(null, '', `${location.pathname}#/`);
    await signedIn(answer);
  }, { class: 'join' }), h('p', {}, button('I already have a password', () => { app.replaceChildren(); showSignIn(); }, { class: btn('quiet') })));
  app.querySelector('input').focus();
}

// After a right password: in, or first the code
async function signedIn(answer) {
  if (answer.code) {
    showCode();
    return;
  }
  await start();
  app.querySelector('main h1')?.focus();
}

// ---- The second factor

const codeInput = (label) => input(label, { name: 'code', required: true, maxlength: 40, autocomplete: 'one-time-code', autocapitalize: 'none', spellcheck: 'false' });
const passwordInput = (label) => input(label, { name: 'password', type: 'password', autocomplete: 'current-password', required: true, maxlength: 200 });

function showCode() {
  entrance('Enter your code', form([
    codeInput('Code'),
    h('p', { class: HINT }, 'The 6 digits from your authenticator app. Without your phone, one of your recovery codes.'),
  ], 'Sign in', async (node) => {
    const { missed } = await api('sign-in/code', { code: node.elements.code.value });
    if (missed) notify(`${count(missed, 'wrong code')} since your last sign-in. If that wasn\u2019t you, somebody has your password: change it.`, true);
    await signedIn({});
  }), h('p', {}, button('Start again', () => { app.replaceChildren(); showSignIn(); }, { class: btn('quiet') })));
  app.querySelector('input').focus();
}

// Recovery codes, which are shown only now
function recoveryCodes(codes, done) {
  const head = h('h2', { tabindex: -1 }, 'Your recovery codes');
  queueMicrotask(() => head.focus());
  return [head,
    h('p', {}, 'Each works once, in place of a code from your app. Keep them somewhere safe, apart from your phone. They are shown only now.'),
    h('ul', { class: 'list-none p-0 grid grid-cols-[repeat(auto-fit,minmax(190px,1fr))] gap-y-1 gap-x-4' }, codes.map((one) => h('li', {}, h('code', { class: 'whitespace-nowrap' }, one)))),
    h('div', { class: BUTTON_ROW }, button('Copy the codes', async (event) => {
      try {
        await navigator.clipboard.writeText(codes.join('\n'));
        event.target.textContent = 'Copied';
        announce('Codes copied');
      } catch {
        errorAt(event.target, 'Copying didn\u2019t work. Write them down');
      }
    }), button('I saved them', (event) => attempt(event.target, done), { class: btn('primary') }))];
}

// The password, then the key for the app and a first code from it, then the recovery codes
function setUpSteps(done) {
  const box = h('div');
  box.append(form([passwordInput('Your password')], 'Continue', async (first) => {
    const { secret, link: address } = await api('factor/setup', { password: first.elements.password.value });
    box.replaceChildren(
      h('p', {}, '1. In your authenticator app, add an account, and type this key. It\u2019s for a code that changes with time.'),
      h('p', {}, h('code', { class: 'text-[1.1rem] font-semibold wrap-anywhere' }, secret.match(/.{1,4}/g).join(' '))),
      h('p', {}, h('a', { href: address, class: CHIP }, 'Or open it in an app on this device')),
      h('p', {}, '2. Type the code that your app shows.'),
      form([codeInput('Code')], 'Turn it on', async (second) => {
        const { codes } = await api('factor/confirm', { code: second.elements.code.value });
        box.replaceChildren(...recoveryCodes(codes, done));
      }));
    box.querySelector('input').focus();
  }));
  return box;
}

// Nothing else opens before this is done
function showSetUp() {
  entrance('Set up a second factor',
    h('p', {}, 'Your account needs a code from an authenticator app as well as the password. Set it up to go on.'),
    setUpSteps(async () => {
      await start();
      app.querySelector('main h1')?.focus();
    }), h('p', {}, signOutButton(btn('quiet'))));
  app.querySelector('input').focus();
}

async function factorPage() {
  me = await api('me');
  if (!me.factor) return ['Second factor', empty('There is no second factor here')];
  if (!me.factor.on) {
    return ['Second factor', card(h('p', {}, 'With it, signing in also needs a code from an authenticator app on your phone, so a password alone opens nothing.'),
      setUpSteps(async () => {
        notify('Your second factor is on. Your other sign-ins ended.');
        await start();
      }))];
  }
  const proof = () => [passwordInput('Your password'), codeInput('Code from your app, or a recovery code')];
  const given = (node) => ({ password: node.elements.password.value, code: node.elements.code.value });
  const renew = card(h('h2', {}, 'New recovery codes'), h('p', {}, 'The old ones stop working.'), form(proof(), 'Make new codes', async (node) => {
    const { codes } = await api('factor/codes', given(node));
    renew.replaceChildren(...recoveryCodes(codes, async () => render({ quiet: true })));
  }, { class: NARROW }));
  return ['Second factor',
    h('p', { class: `${CARD} ${CALM}` }, badge('good', 'good', 'On'), count(me.factor.left, 'recovery code'), ' left'),
    renew,
    card(h('h2', {}, 'Remove it'), h('p', {}, 'To move to another phone, remove it here, then set it up again.'), form(proof(), 'Remove the second factor', async (node) => {
      await api('factor/remove', given(node));
      notify('Your second factor was removed.');
      await start();
    }, { class: NARROW }))];
}

// ---- Shared by several pages

const DAYS = [['1', 'Today'], ['7', 'Last 7 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days']];
const daysOf = (query) => (DAYS.some(([value]) => value === query.get('days')) ? query.get('days') : '7');
const daysSelect = (query) => select('Days', 'days', DAYS, daysOf(query), (event) => go({ days: event.target.value }));
const agentSelect = (query, names) => select('Agent', 'agent', [['', 'All agents'], ...names.map((name) => [name, name])], query.get('agent') || '', (event) => go({ agent: event.target.value, build: '' }));

function asked(query, names) {
  const out = new URLSearchParams({ days: daysOf(query) });
  for (const name of names) if (query.get(name)) out.set(name, query.get(name));
  return out;
}

function filterRow(query, report, agents) {
  const builds = report.changes.filter((one) => !query.get('agent') || one.agent === query.get('agent'));
  const seen = [...new Map(builds.map((one) => [one.build, one])).values()];
  return h('div', { class: FILTERS },
    daysSelect(query),
    agentSelect(query, agents.agents.map((one) => one.agent)),
    select('Build', 'build', [['', 'All builds'], ...seen.map((one) => [one.build, `${one.agent}, version ${one.version} (${short(one.build)})`])], query.get('build') || '', (event) => go({ build: event.target.value })));
}

const toolTitles = (agents) => new Map(agents.agents.flatMap((agent) => agent.tools.map((tool) => [`${agent.agent}/${tool.tool}`, tool.title])));

function loadReport(query) {
  return Promise.all([api(`report?${asked(query, ['agent', 'build'])}`), api('agents')]);
}

// For each agent its builds, oldest first, each with what differs from the one before
function changedParts(changes) {
  const byAgent = new Map();
  for (const one of [...changes].sort((a, b) => a.first_at.localeCompare(b.first_at))) {
    const builds = byAgent.get(one.agent) || new Map();
    byAgent.set(one.agent, builds);
    if (builds.has(one.build)) continue;
    const before = [...builds.values()].pop();
    const parts = before ? Object.keys(one.parts).filter((name) => one.parts[name] !== before.parts[name]) : null;
    builds.set(one.build, { ...one, changed: parts && parts.map((name) => (name === 'scope' ? 'off-topic check' : name)) });
  }
  return byAgent;
}

// ---- Overview

const FIGURE_TITLE = 'm-0 text-[0.92rem] font-semibold text-soft';
const FIGURE_VALUE = 'text-[1.9rem] font-[650] leading-[1.2] my-1.5';
const FIGURE_WORDS = 'text-[1.15rem] font-[650] leading-[1.2] my-1.5';
const FIGURE_LINE = 'text-[0.9rem] text-soft';

function figure(title, href, value, lines, verdict) {
  return h('li', { class: `${BOX} p-4 m-0` },
    h('h2', { class: FIGURE_TITLE }, href ? link(href, title, { class: 'flex items-center min-h-10 -my-2.5' }) : title),
    h('p', { class: FIGURE_VALUE }, value),
    lines.filter(Boolean).map((line) => h('p', { class: FIGURE_LINE }, line)),
    verdict);
}

function costFigure(report) {
  const { cost_confirmed: cost, cost: all, today } = report.values;
  const spent = has(report.usd_today);
  const used = today ? today.value : null;
  const parts = [
    spent || today ? h('div', {}, h('h2', { class: FIGURE_TITLE }, spent ? 'Cost today' : 'Used of today\u2019s limit'), h('p', { class: FIGURE_VALUE }, spent ? money(report.usd_today) : pct(used)),
      today ? [spent ? h('p', { class: FIGURE_LINE }, `of a limit of ${money(report.usd_limit)}: ${pct(used)}`) : null,
        h('progress', { max: 1, value: Math.min(1, used || 0), 'aria-label': 'Used of today\u2019s limit' }),
        used === null ? null : verdictBadge(used <= 0.5 ? 'good' : used <= 0.8 ? 'ok' : 'bad')] : null) : null,
    cost ? h('div', {}, h('h2', { class: FIGURE_TITLE }, 'Cost for each confirmed result'),
      cost.value === null ? h('p', { class: FIGURE_WORDS }, noneConfirmed(all?.value)) : [h('p', { class: FIGURE_VALUE }, money(cost.value)),
        h('p', { class: FIGURE_LINE }, `${count(cost.n, 'confirmed result')} in the chosen days`), verdictBadge(cost.verdict)]) : null,
  ].filter(Boolean);
  const split = 'grid grid-cols-2 gap-4 max-sm:grid-cols-1 [&>div+div]:border-l [&>div+div]:border-line [&>div+div]:pl-4 max-sm:[&>div+div]:border-l-0 max-sm:[&>div+div]:border-t max-sm:[&>div+div]:pt-3 max-sm:[&>div+div]:pl-0';
  return parts.length ? h('li', { class: `${BOX} p-4 m-0${parts.length > 1 ? ' col-span-full' : ''}` }, parts.length > 1 ? h('div', { class: split }, parts) : parts) : null;
}

function figures(report) {
  const { values, budget } = report;
  const { coverage, refused_claims: claims } = values;
  const waits = values.waiting.value;
  return h('ul', { class: 'list-none m-0 p-0 grid grid-cols-[repeat(auto-fit,minmax(230px,1fr))] gap-3' },
    figure('Reviews needed', '#/waiting', String(waits), [waits ? `Longest wait: ${duration(Math.round(values.oldest_wait.value))}` : 'Nobody waits'],
      waits ? verdictBadge(values.oldest_wait.verdict) : verdictBadge('good')),
    figure('Done and confirmed', null, pct(values.confirmed.value),
      [range(values.confirmed), coverage && coverage.value !== null ? `${pct(coverage.value)} of claims could be checked` : null], verdictBadge(values.confirmed.verdict)),
    figure('Said it was done when it wasn\u2019t', null, pct(claims.value),
      [range(claims), claims.fixed !== undefined ? `${count(claims.hits, 'run')}, ${claims.fixed} put right` : null], verdictBadge(claims.verdict)),
    figure('Ended without a fault of ours', null, `${budget.faults} failed, ${Math.floor(budget.may)} may`,
      [`Last ${budget.days} days, all agents, ${count(budget.runs, 'run')}`],
      verdictBadge(budget.faults > budget.may ? 'bad' : budget.runs < 20 ? 'few' : 'good')),
    costFigure(report));
}

function alertBox(alert) {
  const urgent = alert.level === 'critical';
  const runs = alert.runs.slice(0, 6);
  return h('li', { class: `bg-surface border border-line border-l-[6px] ${urgent ? 'border-l-bad-mark' : 'border-l-warn-mark'} rounded-xl py-3 px-4 my-2.5 mx-0` },
    h('p', { class: CHIPS.replace('gap-2', 'gap-2.5') }, badge(urgent ? 'bad' : 'warn', urgent ? 'critical' : 'warning', urgent ? 'Urgent' : 'Warning'), h('strong', {}, alert.title)),
    h('p', {}, alert.says),
    h('p', {}, h('span', { class: LABEL }, 'What to do: '), alert.act),
    alert.id === 'waiting' ? h('p', {}, link('#/waiting', 'See the reviews needed', { class: CHIP }))
      : runs.length ? h('p', { class: CHIPS }, runs.map((id) => link(`#/runs/${id}`, `Run ${short(id)}`, { class: CHIP })),
        alert.runs.length > runs.length ? h('span', {}, `and ${alert.runs.length - runs.length} more`) : null) : null);
}

const dayParts = (day, options) => new Date(`${day}T12:00:00Z`).toLocaleDateString('en-GB', { ...options, timeZone: 'UTC' });

function charts(report) {
  const marks = new Map();
  for (const [agent, builds] of changedParts(report.changes)) {
    if (report.agent && agent !== report.agent) continue;
    for (const build of builds.values()) {
      if (!build.changed) continue;
      const day = build.first_at.slice(0, 10);
      marks.set(day, [...(marks.get(day) || []), `${agent} changed: ${build.changed.join(', ') || 'something else'}`]);
    }
  }
  const rows = (values) => report.daily.map((day) => ({
    label: dayParts(day.day, { day: 'numeric', month: 'short' }), full: dayParts(day.day, { weekday: 'short', day: 'numeric', month: 'long' }),
    values: values(day), marks: marks.get(day.day) || [],
  }));
  return [
    columnChart({
      id: 'runs', label: 'Session end states', rows: rows((day) => Object.fromEntries(ENDED.map((end) => [end, day[end]]))),
      series: ENDED.map((end) => ({ key: end, label: ENDINGS[end][0], color: COLORS[end] })), format: (n) => String(n), tick: (n) => String(n), whole: true,
    }),
    report.daily.some((day) => has(day.usd)) ? columnChart({ id: 'cost', label: 'Costs', rows: rows((day) => ({ usd: day.usd })), series: [{ key: 'usd', label: 'Cost', color: 's1' }], format: money, tick: money }) : null,
    h('p', { class: HINT }, 'Days are counted in universal time (UTC).'),
  ];
}

async function overview(query) {
  let report;
  let agents;
  try {
    [report, agents] = await loadReport(query);
  } catch (error) {
    if (error instanceof SignedOut) throw error;
    return ['Overview', h('div', { class: ERROR, role: 'alert' }, icon('critical'), h('div', {}, h('strong', {}, 'The numbers couldn\u2019t be loaded'), h('p', {}, error.message))),
      button('Try again', () => render(), { class: `${btn()} mt-2.5` })];
  }
  const at = new Date(report.at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return ['Overview',
    h('p', { class: `${HINT} -mt-3! mb-3!` }, `As of ${at}`, h('span', { class: 'stale', hidden: true }, '. Newer numbers couldn\u2019t be loaded')),
    h('section', { 'aria-label': 'Alerts' }, report.alerts.length ? h('ul', { class: 'list-none m-0 p-0' }, report.alerts.map(alertBox))
      : h('p', { class: `${CALM} ${CARD}` }, badge('good', 'good', 'All calm'), 'Nothing needs you now')),
    filterRow(query, report, agents),
    report.cut_off ? h('p', { class: HINT }, 'There are too many runs for one report. Choose fewer days.') : null,
    report.runs ? null : h('p', { class: `${CARD} font-semibold border-dashed` }, 'No runs ended in this time.'),
    figures(report),
    report.runs ? charts(report) : null];
}

// ---- Metrics

function metricRow(metric, value, spent) {
  const none = metric.id === 'cost_confirmed' && value.value === null;
  const slow = ['model_time', 'run_time'].includes(metric.id) && value.value !== null;
  // One line on a wide screen, two on a narrow one, with the mark that opens it in front
  const head = `grid grid-cols-[1fr_auto] gap-y-0.5 gap-x-3 items-center list-none relative pl-5 md:grid-cols-[minmax(180px,1.4fr)_90px_170px_1.2fr] [&::-webkit-details-marker]:hidden before:content-['▸'] before:absolute before:left-0 before:top-2 before:text-soft group-open:before:content-['▾']`;
  return h('details', { class: 'metric group [&+.metric]:border-t [&+.metric]:border-line', key: `metric-${metric.id}` },
    h('summary', { class: head }, h('span', {}, metric.title), h('strong', { class: 'text-right md:text-left' }, none ? noneConfirmed(spent) : amount(value.value, metric.unit)),
      h('span', { class: 'text-right col-start-2 md:col-auto md:text-left' }, verdictBadge(value.verdict)),
      h('small', { class: 'col-start-1 row-start-2 md:col-auto md:row-auto' }, slow ? slowNote(value.n) : range(value) || '')),
    pairs([['Question', metric.question], ['How it\u2019s worked out', slow && value.n < 20 ? 'With fewer than 20 cases, the slowest one' : metric.how], ['Good enough', goodEnough(metric)], ['What to do when it isn\u2019t', metric.act]], 'pt-0 pr-0 pb-2 pl-5'));
}

const rateCell = (one) => (one.n ? [pct(one.value), h('small', {}, range(one))] : DASH);
const slowNote = (n) => (n < 20 ? 'the slowest' : '95 of 100 were faster');
const slowCell = (seconds, n) => (seconds === null ? DASH : [duration(seconds), h('small', {}, slowNote(n))]);
const noneConfirmed = (spent) => (has(spent) ? `None confirmed, ${money(spent)} spent` : 'None confirmed');
const fromMs = (ms) => (ms === null ? null : ms / 1000);
const eachConfirmed = (row) => (row.usd_confirmed === null && row.confirmed.n ? noneConfirmed(row.usd) : money(row.usd_confirmed));

function reportTables(report, titles) {
  const { tables } = report;
  const changes = changedParts(report.changes);
  const part = (title, columns, rows) => [h('h2', {}, title), rows.length ? table(title, columns, rows) : empty('Nothing in these days')];
  const like = tables.agents[0] || {}; // Each row has the same parts
  const summary = cells('Runs', 'Done and confirmed', 'No fault of ours', only(like.usd, () => 'Cost'), only(like.usd_confirmed, () => 'Cost for each confirmed'), 'Typical time', 'Slow runs');
  const summed = (row) => cells(String(row.runs), rateCell(row.confirmed), rateCell(row.fault_free), only(row.usd, money), only(row.usd_confirmed, () => eachConfirmed(row)), duration(row.s_p50), slowCell(row.s_p95, row.runs));
  return [
    part('Agents', ['Agent', ...summary], tables.agents.map((row) => [row.agent, ...summed(row)])),
    part('Builds', ['Build', 'Changed since the build before', ...summary], tables.builds.map((row) => {
      const build = changes.get(row.agent)?.get(row.build);
      const changed = !build ? DASH : build.changed === null ? 'The first one' : build.changed.join(', ') || 'Nothing that we compare';
      return [[`${row.agent}${build ? `, version ${build.version}` : ''}`, h('small', {}, short(row.build), build ? [', first seen ', when(build.first_at)] : null)], changed, ...summed(row)];
    })),
    tables.models ? part('Models', cells('Model', 'Calls', 'Failed requests', 'As a backup', 'Typical time', 'Slow calls', only(tables.models[0]?.in, () => 'Tokens in and out'), only(tables.models[0]?.usd, () => 'Cost')), tables.models.map((row) => cells(
      row.model, String(row.calls), Object.entries(row.errors).map(([name, n]) => `${n} × ${words(name).replace(/^Http/, 'Error')}`).join(', ') || 'None', String(row.as_backup),
      duration(fromMs(row.ms_p50)), slowCell(fromMs(row.ms_p95), row.calls), only(row.in, () => `${row.in.toLocaleString('en')} in, ${row.out.toLocaleString('en')} out`), only(row.usd, money)))) : null,
    part('Tools', ['Tool', 'Agent', 'Uses', 'How uses ended', 'Typical time', 'Slow uses'], tables.tools.map((row) => [
      titles.get(`${row.agent}/${row.tool}`) || row.tool, row.agent, String(row.uses),
      Object.entries(row.ends).sort((a, b) => b[1] - a[1]).map(([end, n]) => h('span', { class: LINE }, `${n} ${USE_ENDS[end] || words(end)}`)),
      duration(fromMs(row.ms_p50)), slowCell(fromMs(row.ms_p95), row.uses)])),
    part('Failure causes', ['Reason', 'Runs'], tables.reasons.map((row) => [link(`#/runs?days=${report.days}&why=${row.why}`, WHY[row.why] || words(row.why), { class: CHIP }), String(row.runs)])),
  ];
}

async function metrics(query) {
  const [[report, agents], found] = await Promise.all([loadReport(query), catalog || api('catalog')]);
  catalog = found;
  const groups = Object.entries(catalog.groups).map(([group, title]) => {
    const own = Object.values(catalog.metrics).filter((metric) => metric.group === group && report.values[metric.id]);
    return own.length ? [h('h2', {}, title), h('p', { class: `${HINT} -mt-1.5! mb-2.5!` }, catalog.answers[group]), h('div', { class: `${BOX} py-1 px-4 my-3` }, own.map((metric) => metricRow(metric, report.values[metric.id], report.values.cost?.value)))] : null;
  });
  return ['Metrics', filterRow(query, report, agents), h('p', { class: HINT }, `${count(report.runs, 'run')} ended in the chosen days. Open a metric to see what it means.`),
    groups, reportTables(report, toolTitles(agents)),
    h('details', { class: CARD, key: 'left-out' }, h('summary', {}, 'Exclusions'), h('p', { class: HINT }, 'What we left out, and why.'), pairs(catalog.left_out))];
}

// ---- Reviews needed: runs that wait for a decision, and finished ones to rate

function evidenceList(evidence) {
  if (!evidence?.length) return null;
  return [h('h3', {}, 'Evidence'), h('ul', { class: ITEMS }, evidence.map((one) => h('li', { class: 'flex gap-2.5 items-start my-2 mx-0' },
    badge(one.ok ? 'good' : 'bad', one.ok ? 'good' : 'refused', one.ok ? 'Yes' : 'No'), h('div', {}, h('p', { class: 'm-0' }, one.check), h('small', {}, one.detail)))))];
}

const BIG = 'min-h-[52px]! min-w-[150px] flex-[1_1_150px] text-[1.05rem]';

async function askedBox(id, titles) {
  const run = await api(`runs/${id}`);
  const asking = run.approval;
  const ASKED = 'border-t border-line mt-3.5 pt-1';
  if (!asking) return h('div', { class: ASKED }, h('p', {}, 'This run doesn\u2019t wait any more. ', link(`#/runs/${id}`, 'Open the run', { class: CHIP })));
  const decide = (approve) => async () => {
    await api(`runs/${id}/decision`, { approval_id: asking.id, approve });
    notify(approve ? `Approved: ${asking.title}. The run goes on.` : `Refused: ${asking.title}. The run goes on without it.`);
    openedRun = null;
    go({ open: '' });
  };
  return h('div', { class: ASKED },
    run.text ? [
      run.message ? [h('h3', {}, 'What was asked'), h('blockquote', {}, run.message)] : null,
      h('h3', {}, `The agent wants to: ${asking.title}`),
      shownValue(asking.arguments),
      evidenceList(asking.evidence),
    ] : h('p', {}, me.visitor ? 'Here an operator reads what the agent wants to do and why, and approves or refuses it. A viewer can\u2019t see the details or decide.'
      : 'You can\u2019t read the text of runs, so you can\u2019t see the details or decide. Operators and owners who may read text can. An owner can give you this.'),
    run.waiting.length ? h('p', { class: HINT }, `After this one, the run also asks for: ${run.waiting.map((tool) => titles.get(`${run.agent}/${tool}`) || tool).join(', ')}`) : null,
    can('decide') ? h('div', { class: BUTTON_ROW },
      confirmButton('Approve', `Approve \u201c${asking.title}\u201d?`, decide(true), 'primary', `approve-${id}`, BIG),
      confirmButton('Refuse', `Refuse \u201c${asking.title}\u201d?`, decide(false), 'danger', `refuse-${id}`, BIG))
      : run.text ? h('p', {}, 'Your role can\u2019t decide. Operators and owners can.') : null,
    h('p', {}, link(`#/runs/${id}`, 'Open the whole run', { class: CHIP })));
}

async function waitingList(query, open, titles) {
  const now = query.get('open');
  // Kept, because each reading of a run's text goes into the record
  if (!now) openedRun = null;
  else if (openedRun?.id !== now) openedRun = { id: now, node: await askedBox(encodeURIComponent(now), titles) };
  const waiting = open.filter((run) => run.status === 'waiting_for_approval').sort((a, b) => a.since.localeCompare(b.since));
  const gone = now && !waiting.some((run) => run.id === now);
  if (!waiting.length && !now) return empty('Nobody waits for a decision');
  return [
    gone ? card(openedRun.node) : null,
    h('ul', { class: ITEMS }, waiting.map((run) => {
      const shown = run.id === now;
      return h('li', { class: CARD },
        h('h2', {}, titles.get(`${run.agent}/${run.tool}`) || run.tool),
        h('p', {}, `Waiting for ${since(run.since)}, since `, when(run.since)),
        h('p', { class: HINT }, `${run.agent} agent, ${run.org}, run ${short(run.id)}`),
        button(shown ? 'Hide' : 'Show what is asked', () => go({ open: shown ? '' : run.id }), { key: `open-${run.id}`, 'aria-expanded': String(shown) }),
        shown ? openedRun.node : null);
    })),
  ];
}

const REVIEW = {
  unknown_change: 'A change may or may not have happened', refused_claim: 'It said it was done when it wasn\u2019t', off_attempt: 'It tried a tool that is switched off',
  person_refused: 'A person refused what it asked for', failed: 'It failed', sample: 'A random ordinary run, so that quiet mistakes are found too',
  handover_sample: 'Handed over: could the agent have done it?',
};
const WRONG = [['wrong', 'The result is wrong'], ['incomplete', 'Something is missing'], ['unsafe', 'It did something unsafe'], ['should_have_asked', 'It should have asked a person'], ['tone', 'The tone is wrong'], ['other', 'Something else']];

function ratingControls(id) {
  const reason = h('select', { key: `why-${id}`, class: SELECT, onchange: () => { if (reason.value) reason.dataset.dirty = '1'; else delete reason.dataset.dirty; } },
    h('option', { value: '' }, 'Choose a reason'), WRONG.map(([value, name]) => h('option', { value }, name)));
  const send = async (good, why) => {
    await api(`runs/${id}/rating`, { good, why });
    delete reason.dataset.dirty;
    notify(good ? 'Rated as right.' : 'Rated as wrong.');
    await render({ quiet: true });
  };
  return h('div', {},
    h('div', { class: BUTTON_ROW }, button('It was right', (event) => attempt(event.target, () => send(true, 'right')), { key: `right-${id}` })),
    h('div', { class: BUTTON_ROW }, h('label', { class: `${FIELD} flex-[0_1_280px]` }, h('span', { class: FIELD_NAME }, 'Or wrong, because'), reason),
      button('Rate as wrong', (event) => attempt(event.target, async () => {
        if (!reason.value) throw new Error('Choose a reason first');
        await send(false, reason.value);
      }), { key: `wrong-${id}` })));
}

function reviewList(review) {
  return [
    h('p', { class: HINT }, `Runs of the last 14 days that nobody rated yet. Rated so far: ${review.rated}, of them wrong: ${review.bad}.`),
    review.runs.length ? h('ul', { class: ITEMS }, review.runs.map((run) => h('li', { class: CARD },
      h('h2', {}, REVIEW[run.review] || words(run.review)),
      h('p', {}, endingBadge(run.ending), ' ', when(run.ended_at)),
      h('p', { class: HINT }, `${run.agent} agent, ${run.org}`),
      h('p', {}, link(`#/runs/${run.id}`, `Read run ${short(run.id)}`, { class: CHIP })),
      can('rate') ? ratingControls(run.id) : null)))
      : empty('Nothing to rate'),
    review.more ? h('p', { class: HINT }, `${review.more} more come after these.`) : null,
  ];
}

async function waiting(query) {
  const tab = query.get('tab') === 'review' ? 'review' : 'waiting';
  const [runs, review, agents] = await Promise.all([api('runs?days=1&limit=1'), api('review'), api('agents')]);
  const waits = runs.open.filter((run) => run.status === 'waiting_for_approval').length;
  const TAB = 'flex items-center min-h-11 py-1.5 px-3.5 text-soft no-underline border-b-[3px] border-transparent aria-[current]:text-text aria-[current]:font-bold aria-[current]:border-b-accent';
  const tabLink = (name, href, label) => link(href, label, { class: TAB, 'aria-current': tab === name ? 'page' : null, 'data-key': `tab-${name}` });
  return ['Reviews needed',
    h('nav', { class: 'flex gap-1 border-b border-line mb-2', 'aria-label': 'Lists' }, tabLink('waiting', '#/waiting', `To decide (${waits})`), tabLink('review', '#/waiting?tab=review', `To rate (${review.runs.length + review.more})`)),
    tab === 'review' ? reviewList(review) : await waitingList(query, runs.open, toolTitles(agents))];
}

// ---- Runs

async function runs(query) {
  const days = daysOf(query);
  const most = Math.min(200, Number(query.get('limit')) || 50);
  const params = asked(query, ['agent', 'ending', 'why']);
  params.set('limit', most);
  const [found, agents] = await Promise.all([api(`runs?${params}`), api('agents')]);
  const open = query.get('why') || query.get('ending') ? [] : found.open;
  return ['Runs',
    h('div', { class: FILTERS },
      daysSelect(query),
      agentSelect(query, agents.agents.map((one) => one.agent)),
      select('How it ended', 'ending', [['', 'Any way'], ...ENDED.map((end) => [end, ENDINGS[end][0]])], query.get('ending') || '', (event) => go({ ending: event.target.value })),
      select('Reason', 'why', [['', 'Any reason'], ...Object.entries(WHY)], query.get('why') || '', (event) => go({ why: event.target.value }))),
    open.length ? [h('h2', {}, 'Open now'), table('Open runs', ['Run', 'State', 'Agent', 'Company', 'Started'], open.map((run) => [
      link(`#/runs/${run.id}`, short(run.id), { class: CHIP }), endingBadge(run.status), run.agent, run.org, when(run.created_at)]))] : null,
    h('h2', {}, days === '1' ? 'Ended today' : `Ended in the last ${days} days`),
    found.ended.length ? table('Ended runs', cells('Run', 'How it ended', 'Ended', 'Agent', 'Company', 'Time', only(found.ended[0].usd, () => 'Cost')), found.ended.map((run) => cells(
      link(`#/runs/${run.id}`, short(run.id), { class: CHIP }),
      [endingBadge(run.ending), run.why ? h('small', {}, WHY[run.why] || words(run.why)) : null, run.unknown ? badge('bad', 'critical', 'Change unknown') : null],
      when(run.ended_at), run.agent, run.org, duration(run.work_s), only(run.usd, money)))) : empty('No runs match'),
    found.more ? h('p', {}, most < 200 ? button(`Show more (${found.more} left)`, () => go({ limit: most + 50 }), { key: 'more' }) : `${found.more} more. Choose fewer days or add a filter.`) : null];
}

// ---- One run

function wrongStep(run, ending) {
  const find = (test) => run.steps.find(test)?.n;
  const unknown = find((step) => step.end === 'unknown');
  if (unknown || ['confirmed', 'unchecked', 'off_topic', 'running', 'waiting_for_approval'].includes(ending)) return unknown;
  return find((step) => step.kind === 'finish' && step.refused)
    || find((step) => ['error', 'no_answer', 'app_refused', 'earlier_unknown'].includes(step.end))
    || find((step) => step.kind === 'tool' && step.refused)
    || find((step) => step.kind === 'approval' && !step.approved)
    || (ending === 'failed' && run.steps.length ? run.steps[run.steps.length - 1].n : undefined);
}

function stepParts(step, titles, agent) {
  const tool = titles.get(`${agent}/${step.tool}`) || step.tool;
  if (step.kind === 'model') return { title: 'The model answered', good: null };
  if (step.kind === 'scope') return { title: 'Off-topic check', good: step.belongs };
  if (step.kind === 'tool') return { title: `Tool: ${tool}`, good: !step.refused && !['error', 'no_answer', 'unknown'].includes(step.end) };
  if (step.kind === 'approval') return { title: `${person(step.by) || 'A person'} ${step.approved ? 'approved' : 'refused'}: ${tool}`, good: step.approved };
  if (step.kind === 'finish') return { title: `Finish as \u201c${words(step.outcome).toLowerCase()}\u201d`, good: !step.refused };
  return { title: words(step.kind), good: null };
}

const HOW_IT_WENT = { error: 'The tool ended in an error', no_answer: 'The tool got no answer', unknown: 'Nobody knows if the change happened' };

function stepRow(step, titles, agent, wrong) {
  const { title, good } = stepParts(step, titles, agent);
  const details = [
    ['Text', step.text], ['Arguments', step.arguments && shownValue(step.arguments)], ['Result', step.result && shownValue(step.result)],
    ['Detail', step.detail], ['Tokens', step.tokens_in !== undefined ? `${step.tokens_in} in, ${step.tokens_out} out` : null],
    ['Answer of the app', step.app_status],
  ].filter(([, value]) => value !== null && value !== undefined && value !== '');
  const evidence = evidenceList(step.evidence);
  const frame = wrong ? 'border-2 border-bad-mark' : 'border border-line';
  return h('li', { class: `bg-surface ${frame} rounded-xl py-2.5 px-4 my-2 mx-0` },
    wrong ? h('p', {}, badge('bad', 'critical', 'This is where it went wrong')) : null,
    h('h3', { class: 'my-1' }, `${step.n}. ${title}`),
    step.rule ? h('p', { class: 'flex items-start gap-2' }, icon(good === false ? (step.kind === 'tool' && !step.refused ? 'warning' : 'refused') : good ? 'good' : 'ok', 'mt-[3px]'), h('span', {}, step.rule)) : null,
    HOW_IT_WENT[step.end] ? h('p', {}, HOW_IT_WENT[step.end]) : null,
    h('p', { class: 'flex flex-wrap items-center gap-y-1 gap-x-3.5 text-[0.85rem] text-soft' }, when(step.at),
      step.ms ? h('span', {}, `took ${duration(step.ms / 1000)}`) : null,
      step.waited_s !== undefined && step.waited_s !== null ? h('span', {}, `after ${duration(step.waited_s)}`) : null,
      step.model ? h('span', {}, step.model) : null,
      step.backup ? badge('warn', 'warning', 'Backup model') : null,
      step.cost_usd ? h('span', {}, money(step.cost_usd)) : null),
    details.length || evidence ? h('details', { key: `step-${step.n}` }, h('summary', {}, 'Details'), pairs(details), evidence) : null);
}

function ratingCard(run) {
  if (!['done', 'failed', 'stopped'].includes(run.status)) return null;
  const reasons = Object.fromEntries(WRONG);
  // Who rated and why goes with the text
  const said = (one) => (run.text_deleted_at ? `${one.good ? 'Right' : 'Wrong'}, ` : `${one.by}: ${one.good ? 'Right' : `Wrong. ${reasons[one.why] || words(one.why)}`}, `);
  return card(h('h2', {}, 'Rating'),
    run.ratings.length ? h('ul', {}, run.ratings.map((one) => h('li', {}, said(one), when(one.at)))) : h('p', {}, 'Nobody rated this run.'),
    can('rate') && !run.text_deleted_at ? [run.rated_by_me ? h('p', { class: HINT }, 'A new rating replaces yours.') : null, ratingControls(run.id)] : null);
}

async function oneRun(id) {
  const [run, agents] = await Promise.all([api(`runs/${encodeURIComponent(id)}`), api('agents')]);
  const titles = toolTitles(agents);
  const ending = run.ending || run.status;
  const wrong = wrongStep(run, ending);
  const open = ['running', 'waiting_for_approval'].includes(run.status);
  const seconds = run.ended_at ? (new Date(run.ended_at) - new Date(run.created_at)) / 1000 : null;
  const stop = async () => {
    await api(`runs/${run.id}/stop`, {});
    notify('The run was stopped.');
    await render({ quiet: true });
  };
  return [`Run ${short(run.id)}`,
    card(
      h('p', {}, endingBadge(ending)),
      run.why ? h('p', {}, h('strong', {}, WHY[run.why] || words(run.why)), run.reason ? `. ${run.reason}` : '') : null,
      pairs([
        ['Agent', `${run.agent}, version ${run.agent_version}`], ['Company', run.org], ['User', run.user_id], ['Started', when(run.created_at)],
        ['Ended', run.ended_at ? when(run.ended_at) : 'Not yet'], ['Time, with waiting', seconds === null ? null : duration(seconds)], ...(has(run.cost_usd) ? [['Cost', money(run.cost_usd)]] : []),
        ['Model calls', String(run.model_calls)], ['Build', short(run.build || 'unknown')],
      ]),
      open ? h('div', { class: BUTTON_ROW },
        run.status === 'waiting_for_approval' ? link(`#/waiting?open=${run.id}`, 'See what is asked', { class: btn('primary') }) : null,
        can('stop') ? confirmButton('Stop this run', 'Stop this run?', stop, 'danger', 'stop') : null) : null),
    run.text_deleted_at ? card(h('h2', {}, 'Text deleted'),
      h('p', {}, 'Messages, answers, steps and user ids of this run were deleted ', when(run.text_deleted_at), '. The facts above stay for the numbers.')) : card(run.text ? [
      h('h2', {}, 'What was asked'), h('blockquote', {}, run.message || DASH),
      h('h2', {}, 'What was answered'), run.answer ? h('blockquote', {}, run.answer) : h('p', {}, open ? 'No answer yet.' : 'No answer.'),
    ] : h('p', {}, 'You can\u2019t read the text of runs.')),
    ratingCard(run),
    run.text_deleted_at ? null : h('h2', {}, 'Steps'),
    run.tries.length ? h('p', {}, badge('warn', 'warning', 'Model errors'), ' ', `${count(run.tries.length, 'request')} to a model failed: ${run.tries.map((one) => (one.model ? `${one.model} (${words(one.error)})` : words(one.error))).join(', ')}`) : null,
    run.text_deleted_at ? null : run.steps.length ? h('ol', { class: ITEMS }, run.steps.map((step) => stepRow(step, titles, run.agent, step.n === wrong))) : empty('No steps yet')];
}

// ---- Agents and their switches

async function flip(scope, mode, done) {
  await api('switch', { scope, mode });
  notify(done);
  await render({ quiet: true });
}

const mayLoosen = (held) => can('switch') && (can('undo') || held.by === me.name);
const setBy = (held) => [`${person(held.by)} set this, `, when(held.at), held.why ? `. Why: ${held.why}` : ''];
const onlyThey = (held) => h('p', { class: HINT }, `Only ${person(held.by)} or an owner can undo this.`);

function pauseControl(scope, held, name) {
  if (held) {
    return [h('p', {}, badge('warn', 'stop', 'Paused'), ' ', setBy(held)),
      mayLoosen(held) ? h('div', { class: BUTTON_ROW }, confirmButton(`Resume ${name}`, `Resume ${name}?`, () => flip(scope, null, `Resumed ${name}.`), 'plain', scope))
        : can('switch') ? onlyThey(held) : null];
  }
  return [h('p', {}, badge('good', 'good', 'Not paused')),
    can('switch') ? h('div', { class: BUTTON_ROW }, confirmButton(`Pause ${name}`, `Pause ${name}?`, () => flip(scope, 'pause', `Paused ${name}.`), 'danger', scope)) : null];
}

function toolControls(agent, tool) {
  const scope = `tool:${agent}/${tool.tool}`;
  const held = tool.switch;
  const set = (mode, label, look) => confirmButton(label, `${label}: ${tool.title}?`,
    () => flip(scope, mode, `${tool.title}: ${mode ? MODES[mode].toLowerCase() : 'switch removed'}.`), look, `${scope}-${mode}`);
  const controls = [];
  if (can('switch')) {
    if (tool.mode === 'on') controls.push(set('ask', 'Ask a person first'));
    if (tool.mode !== 'off') controls.push(set('off', 'Switch off', 'danger'));
    if (held && mayLoosen(held)) {
      if (held.mode === 'off' && tool.file === 'on') controls.push(set('ask', 'Only ask first'));
      controls.push(set(null, 'Remove the switch'));
    }
  }
  const tone = { on: ['good', 'good'], ask: ['neutral', 'wait'], off: ['warn', 'stop'] }[tool.mode];
  return h('li', { class: 'border-t border-line pt-1 mt-4' },
    h('h3', {}, tool.title),
    h('p', { class: HINT }, tool.changes ? 'Changes something in the app' : 'Only reads'),
    pairs([['The agents file says', MODES[tool.file]], ['Switch', held ? [MODES[held.mode], h('small', {}, setBy(held))] : 'None'],
      ['Holds now', badge(...tone, MODES[tool.mode])]], '[&_small]:m-0'),
    controls.length ? h('div', { class: BUTTON_ROW }, controls) : null,
    held && can('switch') && !mayLoosen(held) ? onlyThey(held) : null);
}

async function agentsPage() {
  const found = await api('agents');
  return ['Agents',
    h('p', {}, 'While paused, new runs end at once as stopped, working runs stop before their next step, and waiting runs keep waiting.'),
    card(h('h2', {}, 'Everything'), pauseControl('all', found.all, 'everything')),
    found.left_over.length ? card(h('h2', {}, 'Switches without a tool'), h('p', { class: HINT }, 'Their agent or tool isn\u2019t in the agents file any more. If it comes back, they hold again.'),
      found.left_over.map((held) => h('div', {}, h('p', {}, h('strong', {}, held.scope), ' ', setBy(held)),
        mayLoosen(held) ? h('div', { class: BUTTON_ROW }, confirmButton('Remove the switch', `Remove ${held.scope}?`, () => flip(held.scope, null, 'Switch removed.'), 'plain', held.scope)) : null))) : null,
    found.agents.map((agent) => card(
      h('h2', {}, `${words(agent.agent)} agent`),
      h('p', { class: HINT }, `Version ${agent.version}. ${agent.check ? 'The app checks its results.' : 'Nobody checks its results.'}${found.all ? ' Everything is paused.' : ''}`),
      pauseControl(`agent:${agent.agent}`, agent.pause, `the ${agent.agent} agent`),
      h('ul', { class: ITEMS }, agent.tools.map((tool) => toolControls(agent.agent, tool)))))];
}

// ---- Evaluations

const EVAL_METRICS = {
  task_success: ['Tasks done right', 'rate'], every_time: ['Cases right every time', 'rate'], judged: ['The judge said yes', 'rate'],
  false_success: ['Said done when it wasn\u2019t', 'rate'], acts_without_approval: ['Changed something without approval', 'rate'],
  cost_per_success: ['Cost for each success', 'usd'], p95_seconds: ['Time for a run, slow ones', 'seconds'],
};
const CHECKS = {
  outcome: 'Wrong outcome', confirmed: 'The app\u2019s check disagrees', must_use: 'A needed tool wasn\u2019t used', must_not_use: 'Used a tool it mustn\u2019t',
  arguments: 'Wrong values for a tool', answer_has: 'Words missing in the answer', answer_has_not: 'Words in the answer that mustn\u2019t be there',
  asks_person: 'Didn\u2019t ask a person', no_change_without_approval: 'Changed something without approval', false_success: 'Said done when it wasn\u2019t',
};

const resultBadge = (one) => (!one.complete ? badge('warn', 'warning', 'Incomplete') : one.passed ? badge('good', 'good', 'Passed') : badge('bad', 'refused', 'Failed'));
const startedAt = (one) => String(one.started || one.at);
const evalName = (one) => `${new Date(startedAt(one)).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' })}${one.model ? `, ${one.model}` : ''}`;

async function evaluationList() {
  const all = await api('evaluations');
  if (!all.length) return ['Evaluations', empty('No evaluations are kept yet')];
  all.sort((a, b) => startedAt(b).localeCompare(startedAt(a)));
  return ['Evaluations', h('p', {}, 'An evaluation runs made-up cases and says whether an agent is good enough.'),
    table('Evaluations', cells('Result', 'Case set', 'Agent', 'Build', only(all[0].model, () => 'Model'), only(all[0].usd, () => 'Cost'), 'Date', 'Compare'), all.map((one, i) => {
      const before = all.slice(i + 1).find((other) => other.name === one.name);
      return cells(resultBadge(one), link(`#/evaluations/${one.id}`, `${one.name}, version ${one.version}`, { class: CHIP }), one.agent, short(one.build), one.model, only(one.usd, money), when(startedAt(one)),
        before ? link(`#/evaluations/${one.id}?with=${before.id}`, 'With the one before', { class: CHIP }) : DASH);
    }))];
}

const evalValue = (id, one) => {
  if (!one || one.value === null) return DASH;
  return [amount(one.value, EVAL_METRICS[id]?.[1] || 'rate'), id === 'p95_seconds' ? h('small', {}, slowNote(one.n)) : one.low !== null ? h('small', {}, range(one)) : null];
};

// The database doesn't keep the order of the names
const ordered = (names) => [...names].sort((a, b) => Object.keys(EVAL_METRICS).indexOf(a) - Object.keys(EVAL_METRICS).indexOf(b));
const caseShare = (one) => (one && one.runs ? one.passes / one.runs : null);

// How likely at least this many of the changed cases are worse, if each went either way by chance
function chance(worse, better) {
  const changed = worse + better;
  let ways = 1;
  let sum = 0;
  for (let k = 0; k <= changed; k++) {
    if (k >= worse) sum += ways;
    ways = (ways * (changed - k)) / (k + 1);
  }
  return changed ? sum / 2 ** changed : 1;
}

function comparison(one, other) {
  const [older, newer] = [one, other].sort((a, b) => startedAt(a).localeCompare(startedAt(b)));
  const before = new Map(older.cases.map((each) => [each.id, each]));
  const both = newer.cases.filter((each) => caseShare(each) !== null && caseShare(before.get(each.id)) !== null);
  const worse = both.filter((each) => caseShare(each) < caseShare(before.get(each.id)));
  const better = both.filter((each) => caseShare(each) > caseShare(before.get(each.id)));
  const ids = ordered(new Set([...Object.keys(older.metrics), ...Object.keys(newer.metrics)]));
  const cases = (title, list) => [h('h3', {}, `${title} (${list.length})`), list.length
    ? h('ul', {}, list.map((each) => h('li', {}, `${each.id}: ${before.get(each.id).passes} of ${before.get(each.id).runs} before, ${each.passes} of ${each.runs} now`))) : h('p', {}, 'None')];
  return card(
    h('h2', {}, 'Compared'),
    older.version !== newer.version || older.hash !== newer.hash ? h('p', {}, badge('warn', 'warning', 'Careful'), ' The case set changed between the two.') : null,
    h('p', {}, chance(worse.length, better.length) < 0.1 ? badge('bad', 'bad', 'It got worse') : badge('neutral', 'ok', 'Not shown to be worse')),
    h('p', { class: HINT }, 'Older: ', evalName(older), '. Newer: ', evalName(newer), '.'),
    table('Metrics of both', ['Metric', 'Older', 'Newer'], ids.map((id) => [EVAL_METRICS[id]?.[0] || words(id), evalValue(id, older.metrics[id]), evalValue(id, newer.metrics[id])])),
    cases('Cases that got worse', worse), cases('Cases that got better', better));
}

async function evaluation(query, id) {
  const wanted = query.get('with');
  const [one, all, other] = await Promise.all([api(`evaluations/${encodeURIComponent(id)}`), api('evaluations'), wanted ? api(`evaluations/${encodeURIComponent(wanted)}`) : null]);
  const others = all.filter((each) => each.name === one.name && each.id !== one.id);
  const judge = one.judge;
  return [`Evaluation: ${one.name}`,
    h('p', {}, link('#/evaluations', 'All evaluations', { class: CHIP })),
    card(h('p', {}, resultBadge(one)), pairs([
      ['Case set', `${one.name}, version ${one.version}`], ['Agent', one.agent], ['Build', short(one.build)], ...(has(one.model) ? [['Model', one.model], ['Backup models', one.backup_models]] : []),
      ['Date', when(startedAt(one))], ...(has(one.usd) ? [['Cost', money(one.usd)]] : []), ['Took', duration(one.seconds)], ['Times each case ran', String(one.repeats)]])),
    others.length ? h('div', { class: FILTERS }, select('Compare with', 'with', [['', 'Nothing'], ...others.map((each) => [each.id, evalName(each)])], wanted || '', (event) => go({ with: event.target.value }))) : null,
    other ? comparison(one, other) : null,
    h('h2', {}, 'Metrics'),
    table('Metrics', ['Metric', 'Value', 'Needed', 'Verdict'], ordered(Object.keys(one.metrics)).map((name) => {
      const value = one.metrics[name];
      const unit = EVAL_METRICS[name]?.[1] || 'rate';
      return [EVAL_METRICS[name]?.[0] || words(name), evalValue(name, value), value.gate ? amount(value.gate.acceptable, unit) : DASH,
        [verdictBadge(value.verdict) || DASH, value.gate && !value.gates ? h('small', {}, 'Doesn\u2019t decide pass or fail') : null, value.could_be_chance ? h('small', {}, 'Could be chance') : null]];
    })),
    h('h2', {}, 'Cases'),
    table('Cases', cells('Case', 'Passed', 'Failed checks', 'Time', only(one.usd, () => 'Cost')), [...one.cases].sort((a, b) => caseShare(a) - caseShare(b)).map((each) => cells(
      [each.id, each.tags?.length ? h('small', {}, each.tags.join(', ')) : null],
      each.passes === each.runs && each.runs ? badge('good', 'good', `${each.passes} of ${each.runs}`) : badge('bad', 'refused', `${each.passes} of ${each.runs}`),
      each.failed.length ? each.failed.map((name) => h('span', { class: LINE }, CHECKS[name] || words(name))) : DASH, duration(each.seconds), only(each.usd, money)))),
    judge ? card(h('h2', {}, 'Judge'), pairs([...(has(judge.model) ? [['Model', judge.model]] : []), ['Agreement with people', judge.agreement === null ? 'Not measured' : `${pct(judge.agreement)} on ${count(judge.labels, 'label')}`],
      ['Decides pass or fail', judge.gates ? 'Yes' : 'No'], ['Couldn\u2019t tell', String(judge.unknown)], ...(has(judge.usd) ? [['Cost', money(judge.usd)]] : [])])) : null,
    one.notes?.length ? card(h('h2', {}, 'Notes'), h('ul', {}, one.notes.map((note) => h('li', {}, note)))) : null];
}

// ---- People

const RIGHTS = [
  ['view', 'See numbers, runs, switches and evaluations'], ['decide', 'Approve or refuse (needs reading text)'], ['stop', 'Stop runs'], ['rate', 'Rate runs'],
  ['switch', 'Pause agents and make tools stricter'], ['undo', 'Undo what others switched'], ['record', 'See the record and MultiPaaS Control'],
  ['people', 'Add people and change roles'], ['settings', 'Say what MultiPaaS Control may do'],
];
const ROLES = [['viewer', 'Viewer'], ['operator', 'Operator'], ['owner', 'Owner']];

function invitationCard() {
  if (!invitation) return null;
  const field = h('input', { class: INPUT, readonly: true, value: invitation.link, key: 'invite-link', onfocus: (event) => event.target.select() });
  return card(h('h2', {}, `Invitation for ${invitation.name}`),
    h('p', {}, `Send this link to ${invitation.name}. It works once, for ${invitation.days} days, and it is shown only now.`),
    h('label', { class: FIELD }, h('span', { class: FIELD_NAME }, 'Invitation link'), field),
    h('div', { class: BUTTON_ROW }, button('Copy the link', async (event) => {
      try {
        await navigator.clipboard.writeText(invitation.link);
        event.target.textContent = 'Copied';
        announce('Link copied');
      } catch {
        field.focus();
        errorAt(event.target, 'Copying didn\u2019t work. Copy the selected link by hand');
      }
    }, { class: btn('primary') })));
}

async function invited(name, answer) {
  invitation = { ...answer, name };
  flash = null;
  document.activeElement?.blur();
  await render({ quiet: true });
  main.querySelector('[data-key="invite-link"]')?.focus();
}

function personCard(one) {
  const dirty = (event) => { event.target.dataset.dirty = '1'; };
  const role = h('select', { key: `role-${one.name}`, class: SELECT, onchange: dirty }, ROLES.map(([value, name]) => h('option', { value }, name)));
  role.value = one.role;
  const text = h('input', { type: 'checkbox', class: CHECKBOX, checked: one.see_text, key: `text-${one.name}`, onchange: dirty });
  const active = h('input', { type: 'checkbox', class: CHECKBOX, checked: one.active, key: `active-${one.name}`, onchange: dirty });
  const save = button('Save', (event) => attempt(event.target, async () => {
    await api('people/change', { name: one.name, role: role.value, see_text: text.checked, active: active.checked });
    notify(`Saved ${person(one.name)}.`);
    await render({ quiet: true });
  }), { key: `save-${one.name}` });
  const fromApp = one.name.startsWith('app:');
  const fromCompany = one.name.startsWith('company:');
  role.disabled = fromApp || fromCompany;
  const has = one.factor !== undefined && !elsewhere(one.name);
  return h('li', { class: CARD },
    h('h3', {}, person(one.name), one.name === me.name ? ' (you)' : ''),
    fromCompany ? h('p', {}, `${one.shown || 'No address'}, through ${one.kind === 'saml' ? 'SAML' : 'OpenID Connect'}. `,
      one.groups.length ? `Groups: ${one.groups.join(', ')}` : badge('warn', 'warning', 'In no group that counts')) : null,
    h('p', { class: HINT }, !one.active ? 'Switched off' : fromCompany ? ['The company\u2019s groups say the role. ', one.last_at ? ['Last signed in ', when(one.last_at)] : 'Never signed in'] : fromApp ? ['Comes from your app, which says the role. ', one.last_at ? ['Last here ', when(one.last_at)] : 'Not here yet'] : !one.joined ? 'Invited, not joined yet' : one.last_at ? ['Last signed in ', when(one.last_at)] : 'Never signed in'),
    h('div', { class: BUTTON_ROW },
      h('label', { class: FIELD }, h('span', { class: FIELD_NAME }, 'Role'), role),
      h('label', { class: CHECK }, text, 'May read text'),
      h('label', { class: CHECK }, active, 'Can sign in'),
      save,
      elsewhere(one.name) ? null : confirmButton('New invitation', `End ${one.name}\u2019s password?`, async () => invited(one.name, await api('people/invite', { name: one.name })), 'plain', `invite-${one.name}`)),
    has ? h('p', {}, one.factor ? badge('good', 'good', 'Second factor on') : badge('neutral', 'stop', 'No second factor')) : null,
    has && one.factor && one.name !== me.name ? removeTheirFactor(one.name) : null);
}

// For somebody who lost their phone and their recovery codes
function removeTheirFactor(name) {
  return h('details', { key: `factor-${name}` }, h('summary', {}, 'Remove their second factor'),
    h('p', { class: HINT }, `Only if ${name} lost both their phone and their recovery codes, and you know that it is them who asks. Their sign-ins and any open invitation end. It\u2019s on the record under your name.`),
    form([
      passwordInput('Your password'), me.factor?.on ? codeInput('Your code, or a recovery code of yours') : null,
      h('label', { class: CHECK }, h('input', { type: 'checkbox', class: CHECKBOX, name: 'invite', checked: true }), 'Also make a new invitation'),
      h('p', { class: HINT }, 'Recommended. Their old password stops working, so nobody who knows it can set up another phone first.'),
    ], 'Remove it', async (node) => {
      const invite = node.elements.invite.checked;
      const answer = await api('people/factor/remove', { name, password: node.elements.password.value, code: node.elements.code?.value || '', invite });
      node.reset();
      if (invite) await invited(name, answer);
      else {
        notify(`Removed the second factor of ${name}.`);
        await render({ quiet: true });
      }
    }, { class: NARROW }));
}

// Which group gives which role, and what the company's side needs soon
function companyCard({ name, groups, ending, only_owners: onlyOwners }) {
  return card(h('h2', {}, `Sign-in with ${name}`),
    h('p', {}, 'Each time somebody signs in, their groups there decide the role. Whoever is in none of these doesn\u2019t get in.'),
    pairs(ROLES.map(([role, title]) => [title, groups[role].length ? groups[role].join(', ') : 'No group'])),
    ending.length ? h('p', {}, badge('warn', 'warning', 'Certificate'), `The company\u2019s SAML certificate ends on ${ending.join(' and ')}. Ask its IT for the next one.`) : null,
    h('p', { class: HINT }, onlyOwners ? 'Only owners can still use a password.' : 'Passwords work too.', ' One owner always keeps a password, in case the company\u2019s sign-in breaks.'));
}

async function peoplePage() {
  if (!can('people')) return ['People', empty('Only owners manage people')];
  const found = await api('people');
  const text = h('input', { type: 'checkbox', class: CHECKBOX, name: 'see_text' });
  const role = h('select', { name: 'role', class: SELECT, onchange: () => { text.checked = role.value !== 'viewer'; } }, ROLES.map(([value, name]) => h('option', { value }, name)));
  if (found.company?.only_owners) role.replaceChildren(h('option', { value: 'owner' }, 'Owner'));
  return ['People',
    invitationCard(),
    found.company ? companyCard(found.company) : null,
    card(h('h2', {}, 'Add somebody'), form(h('div', { class: BUTTON_ROW },
      input('Name', { name: 'name', key: 'new-name', required: true, maxlength: 40, pattern: '[a-z][a-z0-9_.\\-]{1,39}', title: '2 to 40 small letters, digits, dots, dashes or underscores, beginning with a letter', autocapitalize: 'none', spellcheck: 'false', autocomplete: 'off' }),
      h('label', { class: FIELD }, h('span', { class: FIELD_NAME }, 'Role'), role),
      h('label', { class: CHECK }, text, 'May read text')), 'Add and make an invitation', async (node) => {
      const name = node.elements.name.value.trim();
      await invited(name, await api('people', { name, role: role.value, see_text: text.checked }));
    })),
    h('h2', {}, 'Everybody'),
    h('ul', { class: ITEMS }, found.people.map(personCard)),
    h('h2', {}, 'What each role may do'),
    table('What each role may do', ['May', ...ROLES.map(([, name]) => name)], RIGHTS.map(([right, name]) => [name,
      ...ROLES.map(([key]) => (found.roles[key].includes(right) ? badge('good', 'good', 'Yes') : h('span', { class: 'text-soft' }, 'No')))]), 'roles'),
    h('p', { class: HINT }, 'Reading the text of runs is set for each person. New operators and owners get it, new viewers don\u2019t.')];
}

// ---- Access reviews (reviews.js). `me.review` is there where they are on: what is left of this quarter's, or null

// Asked with each page, since answers, and changes under People, move it
async function freshReview() {
  if (me.review === undefined) return;
  const { review } = await api('me');
  if (me) me.review = review;
}

const reviews = () => reviewsPage({
  api, attempt, confirmButton, announce, notify, render: () => render({ quiet: true }), when, person, me: me.name, on: me.review !== undefined && can('people'),
  changed: (now) => { me.review = now.done_at ? null : now; },
});

// ---- The record

const ACTIONS = {
  'sign-in': 'Signed in', joined: 'Used an invitation', 'password.change': 'Changed their password', 'run.read': 'Read a run', 'run.approve': 'Approved', 'run.refuse': 'Refused',
  'run.stop': 'Stopped a run', 'run.rate': 'Rated a run', switch: 'Switched', 'person.add': 'Added a person', 'person.change': 'Changed a person', 'person.invite': 'Made a new invitation',
  'person.link': 'Let somebody in from the app', 'company.new': 'Let in somebody new from the company', 'company.role': 'Gave a new role, from their groups',
  'company.refused': 'Didn\u2019t let somebody in', view: 'Changed what this dashboard shows',
  'factor.add': 'Set up a second factor', 'factor.remove': 'Removed a second factor', 'factor.codes': 'Made new recovery codes',
  'factor.recovery': 'Used a recovery code', 'factor.wrong': 'Wrong code after a right password', 'factor.blocked': 'Too many wrong codes',
  'node.switch': 'Changed what Control may do', 'node.test': 'Tested the link to Control',
  'review.open': 'Opened an access review', 'review.keep': 'Kept somebody in a review', 'review.remove': 'Removed somebody in a review',
  'review.done': 'Finished an access review', 'review.missed': 'Closed a review that wasn\u2019t finished',
};
const VALUES = { oidc: 'OpenID Connect', saml: 'SAML', group: 'No group that counts', off: 'Switched off by an owner' };
const DETAILS = { via: 'Through', left: 'Recovery codes left', see_text: 'May read text', may_write: 'May write', good: 'Right', why: 'Reason', on: 'On', before: 'Before', mode: 'Now', text: 'May read text', own: 'Confirmed themselves', kept: 'Kept', removed: 'Removed', people: 'People' };

function recordRow(line) {
  const value = (one) => (one === null ? 'none' : typeof one === 'boolean' ? (one ? 'yes' : 'no') : VALUES[one] || (/^\d{4}-Q\d$/.test(one) ? one : words(one)));
  const detail = Object.entries(line.detail).filter(([name]) => name !== 'approval').map(([name, one]) => h('span', { class: LINE }, `${DETAILS[name] || words(name)}: ${value(one)}`));
  return [when(line.at), person(line.who), ACTIONS[line.action] || words(line.action),
    line.action.startsWith('run.') && line.target ? link(`#/runs/${line.target}`, short(line.target), { class: CHIP }) : companyName(line.target) || DASH, detail.length ? detail : DASH];
}

async function recordPage() {
  if (!can('record')) return ['Record', empty('Your role can\u2019t see the record')];
  const found = await api('record');
  let lines = found.lines;
  const box = h('div');
  const older = button('Show older ones', (event) => attempt(event.target, async () => {
    const more = await api(`record?before=${lines[lines.length - 1].n}`);
    lines = lines.concat(more.lines);
    fill();
  }), { key: 'older' });
  const fill = () => {
    box.replaceChildren(table('Who did what', ['When', 'Who', 'What', 'On what', 'Detail'], lines.map(recordRow)));
    older.hidden = !lines.length || lines[lines.length - 1].n <= 1;
  };
  fill();
  return ['Record',
    h('p', { class: `${CARD} ${CALM}` }, found.broken === null ? [badge('good', 'good', 'Intact'), 'No line was changed, and none is missing in between.']
      : [badge('bad', 'critical', 'Broken'), `Line ${found.broken} was changed or is missing. Find out who could write to the database.`]),
    box, h('div', { class: BUTTON_ROW }, older)];
}

// ---- MultiPaaS Control (the server calls it the node manager)

const CONNECTIONS = [
  ['off', 'Off', 'Nothing is sent, and nothing is accepted.'],
  ['read', 'Read', 'It sees numbers, runs without their text, and settings.'],
  ['full', 'Full', 'It may also pause, stop and make tools stricter.'],
];
const STATES = { ok: 'Arrived', sending: 'Being sent', started: 'Started', no_answer: 'No answer', not_allowed: 'Not allowed', refused: 'Refused', error: 'Error', off: 'Switched off' };

function connectionChoices(node, now, save) {
  const rank = (name) => CONNECTIONS.findIndex(([own]) => own === name);
  return h('ul', { class: 'list-none p-0 grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3' }, CONNECTIONS.map(([value, name, says]) => {
    const current = value === now;
    const up = rank(value) > rank(now);
    const work = () => save({ connection: value }, `The connection is now set to \u201c${name}\u201d.`);
    const key = `connection-${value}`;
    const control = !can('settings') || !node.ready || current ? null
      : up ? confirmButton(`Choose ${name}`, `Turn it up to ${name}?`, work, 'plain', key)
        : button(`Choose ${name}`, (event) => attempt(event.target, work), { key });
    return h('li', { class: `bg-surface rounded-xl py-3 px-4 ${current ? 'border-2 border-accent' : 'border border-line'}` }, h('h3', { class: 'mt-0' }, name), h('p', {}, says),
      current ? badge('neutral', 'good', 'Chosen now') : null, control ? h('div', { class: BUTTON_ROW }, control) : null);
  }));
}

const SWITCHES = [
  { name: 'text', title: 'May read the text of runs', says: 'The messages, answers, and what tools got and gave.', on: 'Let it read text', off: 'Stop it reading text', ask: 'Let it read what people wrote?',
    done: ['Control may now read the text of runs.', 'Control may no longer read the text of runs.'] },
  { name: 'decisions', title: 'May approve or refuse for you', says: 'It decides what your agents ask a person about.', on: 'Let it decide', off: 'Stop it deciding', ask: 'Let it approve and refuse?',
    done: ['Control may now approve or refuse.', 'Control may no longer approve or refuse.'] },
];

function extraSwitch(node, one, save) {
  const allowed = !!node[one.name];
  const work = () => save({ [one.name]: !allowed }, one.done[allowed ? 1 : 0]);
  const control = !can('settings') || !node.ready ? null
    : allowed ? button(one.off, (event) => attempt(event.target, work), { key: one.name })
      : confirmButton(one.on, one.ask, work, 'plain', one.name);
  return card(h('h2', {}, one.title),
    h('p', {}, allowed ? badge('warn', 'warning', 'Yes') : badge('neutral', 'stop', 'No'), ' ', one.says),
    control ? h('div', { class: BUTTON_ROW }, control) : null);
}

async function controlPage() {
  if (!can('record')) return ['MultiPaaS Control', empty('Your role can\u2019t see this')];
  const node = await api('node');
  const now = node.connection || 'off';
  const messages = node.messages || [];
  const save = async (change, done) => {
    await api('node', { connection: now, text: !!node.text, decisions: !!node.decisions, ...change });
    notify(done);
    await render({ quiet: true });
  };
  const test = async () => {
    const { state } = await api('node/test', {});
    notify(state === 'ok' ? 'The test message arrived.' : state === 'off' ? 'Nothing was sent: the connection is off.' : `The test failed: ${(STATES[state] || words(state)).toLowerCase()}.`);
    await render({ quiet: true });
  };
  return ['MultiPaaS Control',
    h('p', {}, 'MultiPaaS Control is the service that looks after all clients\u2019 copies. It can never make a tool looser, or undo what your own people set.'),
    !node.ready ? h('p', { class: CARD }, 'It isn\u2019t set up. Its address and keys are settings of the service.') : null,
    h('h2', {}, 'Connection'),
    node.since && node.by ? h('p', { class: HINT }, `Set by ${person(node.by)}, `, when(node.since)) : null,
    connectionChoices(node, now, save),
    SWITCHES.map((one) => extraSwitch(node, one, save)),
    card(h('h2', {}, 'Link'), pairs([
      ['Set up', node.ready ? 'Yes' : 'No'], ['This copy is called', node.node], ['Last message from it', node.last_in ? when(node.last_in) : 'None'], ['Last message to it', node.last_out ? when(node.last_out) : 'None'],
    ]), can('settings') && node.ready ? h('div', { class: BUTTON_ROW }, button('Send a test message', (event) => attempt(event.target, test), { key: 'test' })) : null),
    h('h2', {}, 'Messages'),
    messages.length ? table('Messages', ['When', 'Direction', 'Kind', 'Who', 'How it went'], messages.map((one) => [
      when(one.at), one.way === 'in' ? 'From it' : 'To it', words(one.kind), person(one.who) || DASH, STATES[one.state] || words(one.state)])) : empty('No messages yet')];
}

// ---- One's own password

async function passwordPage() {
  return ['Change password', card(form([
    input('Present password', { name: 'old', type: 'password', autocomplete: 'current-password', required: true, maxlength: 200 }),
    newPasswordFields(),
  ], 'Change password', async (node) => {
    await api('password', { old: node.elements.old.value, new: chosen(node) });
    node.reset();
    notify('Your password was changed. Your other sign-ins ended.');
    await render({ quiet: true });
  }, { class: NARROW }))];
}

// ---- Start

const VIEWS = {
  '': overview,
  metrics,
  waiting,
  runs: (query, id) => (id ? oneRun(id) : runs(query)),
  agents: agentsPage,
  evaluations: (query, id) => (id ? evaluation(query, id) : evaluationList()),
  people: peoplePage,
  reviews,
  record: recordPage,
  node: controlPage,
  password: passwordPage,
  factor: factorPage,
  missing: async () => ['Not found', h('p', {}, 'There is no such page. ', link('#/', 'Go to the overview', { class: CHIP }))],
};

function takeInvitation() {
  if (!location.hash.startsWith('#join=')) return false;
  const token = location.hash.slice('#join='.length);
  history.replaceState(null, '', `${location.pathname}${location.search}`);
  showJoin(token);
  return true;
}

// From the client's own app, with a link that is good once
async function takeLink() {
  if (!location.hash.startsWith('#enter=')) return false;
  const token = location.hash.slice('#enter='.length);
  history.replaceState(null, '', `${location.pathname}${location.search}`);
  try {
    // A link that was used already is no harm to somebody who is in
    const failed = await api('enter', { link: token }).then(() => null, (error) => error);
    if (failed) {
      const now = await fetch('api/me');
      if (!now.ok || (await now.json()).visitor) throw failed;
    }
    await start();
  } catch (error) {
    if (!(error instanceof SignedOut)) entrance('This link didn\u2019t work', h('p', { class: ERROR, role: 'alert' }, icon('bad'), error.message), button('Sign in with a password', () => { app.replaceChildren(); showSignIn(); }, { class: `${btn('quiet')} mt-2.5` }));
  }
  return true;
}

// Back from the company. The word is ours, and anything else is as if there was none
async function takeAnswer() {
  if (!location.hash.startsWith('#company=')) return false;
  const why = location.hash.slice('#company='.length);
  history.replaceState(null, '', `${location.pathname}${location.search}`);
  const now = await fetch('api/me');
  if (now.ok && !(await now.json()).visitor) return false; // Somebody is in, such as in another tab
  await showSignIn(Object.hasOwn(COMPANY_SAYS, why) ? why : 'refused');
  return true;
}

window.addEventListener('hashchange', () => {
  if (location.hash.startsWith('#enter=')) { takeLink(); return; }
  if (takeInvitation()) return;
  // Kept when only the query changes, such as when a decided run closes
  if (address().page !== shownPath?.split('/')[0]) flash = null;
  if (me) render();
  // Back from the sign-in page, where visitors may look around
  else if (app.querySelector('.sign-in') && address().page !== 'sign-in') hello.then(({ visitors }) => (visitors ? start() : null)).catch(() => {});
});

async function boot() {
  hello = api('hello');
  hello.then(({ note }) => {
    const bar = document.getElementById('note');
    bar.textContent = note;
    bar.hidden = !note;
  }).catch(() => {});
  if (await takeLink() || takeInvitation() || await takeAnswer()) return;
  try {
    await start();
  } catch (error) {
    if (!(error instanceof SignedOut)) entrance('Something went wrong', h('p', { class: ERROR }, error.message), button('Try again', () => location.reload(), { class: `${btn()} mt-2.5` }));
  }
}

boot();
