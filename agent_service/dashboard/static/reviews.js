// Access reviews: each quarter an owner keeps or removes everybody who can sign in. The page, and the reminder on the others
import {
  BUTTON_ROW, BOX, CARD, DASH, HINT, ITEMS, LABEL, badge, btn, card, count, empty, h, icon, link, pairs, table, words,
} from './charts.js';

const SOURCES = { password: 'A password here', app: 'Your app', company: 'Company sign-in' };
const yes = (value) => (value ? 'Yes' : 'No');
const day = (at) => h('time', { datetime: at }, new Date(at).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }));
const named = (quarter) => `Quarter ${quarter.slice(-1)} of ${quarter.slice(0, 4)}`;
const late = () => badge('bad', 'critical', 'Late');

// On each page, for owners, until the review is finished
export function reviewBanner(review) {
  if (!review) return null;
  const tone = review.overdue ? 'border-bad-mark text-bad [&_a]:text-inherit' : 'border-warn-mark';
  return h('p', { class: `flex items-start gap-2 mt-0 mb-4 mx-0 py-2.5 px-3.5 border border-l-[6px] rounded-lg bg-surface ${tone}` }, icon(review.overdue ? 'critical' : 'warning', 'mt-[3px]'),
    h('span', {}, h('strong', {}, review.overdue ? 'The access review is late. ' : 'Access review. '),
      review.left ? `${count(review.left, 'person', 'people')} still to check, ` : 'Everybody is checked, and it still has to be finished, ',
      review.overdue ? 'it was due on ' : 'due on ', day(review.due_at), '. ', link('#/reviews', 'Open the review')));
}

function outcome(one, running) {
  if (one.answer === 'remove' && !one.stale) return badge('neutral', 'refused', 'Removed');
  if (running && !one.active) return badge('neutral', 'stop', 'Switched off');
  if (one.stale) return badge('warn', 'warning', 'Check again');
  if (one.answer === 'keep') return badge('good', 'good', 'Kept');
  if (running) return badge('warn', 'wait', 'Not checked');
  return badge('neutral', 'stop', 'No answer');
}

// `tools` are the app's own: when, attempt, confirmButton, announce, notify, me
function personCard(one, quarter, send, tools) {
  const id = `review-${one.name.replace(/[^a-z0-9]/g, '-')}`;
  const answered = one.answer && !one.stale;
  const said = one.by ? [one.answer === 'keep' ? 'Kept by ' : 'Removed by ', one.by === tools.me ? 'you' : tools.person(one.by), ', ', tools.when(one.at), one.own ? '. The only owner, so they confirmed themselves' : null] : null;
  let hint = null;
  if (one.stale && one.answer === 'remove') hint = 'Removed, and switched on again under People since. So check again.';
  else if (one.stale && one.own) hint = 'Confirmed themselves, and there is another owner now, who has to do it.';
  else if (one.stale) hint = `Kept as ${one.answered_role}${one.answered_see_text ? ', reading text' : ', not reading text'}. That changed since, so check again.`;
  else if (!one.active) hint = one.answer === 'remove' ? null : 'Switched off since the review began. Needs no answer.';
  else if (one.name === tools.me && !one.may_confirm) hint = 'Another owner has to confirm you, and nobody can remove themselves.';
  else if (one.name === tools.me && one.answer !== 'keep') hint = 'You are the only owner, so you confirm yourself. The record says so.';
  else if (!one.may_remove && one.name !== tools.me) hint = 'The last owner with a password can\u2019t be removed.';
  const answer = (keep) => send('reviews/answer', { quarter, name: one.name, keep }, `${keep ? 'Kept' : 'Removed'} ${one.shown || one.name}.`, id);
  const keep = one.may_confirm && !(one.answer === 'keep' && answered)
    ? h('button', { type: 'button', class: btn('primary'), key: `keep-${id}`, 'aria-describedby': id, onclick: (event) => tools.attempt(event.target, () => answer(true)) }, 'Keep') : null;
  const remove = one.may_remove ? tools.confirmButton('Remove', `Remove ${one.shown || one.name}?`, () => answer(false), 'danger', `remove-${id}`) : null;
  remove?.setAttribute('aria-describedby', id);
  return h('li', { class: `${BOX} p-4 m-0 flex flex-col` },
    h('div', { class: 'flex flex-wrap items-center justify-between gap-2' }, h('h3', { class: 'm-0', id, key: id, tabindex: -1 }, one.shown || one.name, one.name === tools.me ? ' (you)' : ''), outcome(one, true)),
    pairs([
      ['Name here', one.shown ? tools.person(one.name) : null], ['Role', words(one.role)], ['May read text', yes(one.see_text)], ['Signs in with', SOURCES[one.source]],
      ['Company groups', one.groups?.length ? one.groups.join(', ') : null], ['Last sign-in', one.last_at ? tools.when(one.last_at) : 'Never'],
    ], '[&_.pairs>div]:grid-cols-[110px_1fr]! [&>div]:grid-cols-[110px_1fr]!'),
    said ? h('p', { class: HINT }, said) : null,
    hint ? h('p', { class: HINT }, hint) : null,
    keep || remove ? h('div', { class: `${BUTTON_ROW} mt-auto! pt-3 mb-0!` }, keep, remove) : null);
}

// What was decided, which doesn't change any more
function decided(review, tools) {
  return table(`People of the review of ${named(review.quarter)}`, ['Person', 'Role', 'May read text', 'Signs in with', 'Answer', 'By', 'When'], review.people.map((one) => [
    one.shown ? [one.shown, h('small', {}, tools.person(one.name))] : one.name, words(one.role), yes(one.see_text), SOURCES[one.source],
    [outcome(one, false), one.own ? h('small', {}, 'Confirmed themselves') : null], one.by ? tools.person(one.by) : DASH, one.at ? tools.when(one.at) : DASH]));
}

const tally = (review) => `${count(review.people.filter((one) => one.answer === 'keep').length, 'person', 'people')} kept, ${review.people.filter((one) => one.answer === 'remove').length} removed.`;

function progress(review, send, tools) {
  // Somebody switched off needs no answer, so isn't counted
  const all = review.people.filter((one) => one.active || one.answer === 'remove').length;
  const done = all - review.left;
  const checked = `${done} of ${all} checked`;
  const finish = h('button', {
    type: 'button', class: `${btn('primary')} disabled:cursor-not-allowed!`, key: 'finish', disabled: review.left > 0, 'aria-describedby': 'finish-why',
  }, 'Finish the review');
  finish.addEventListener('click', () => tools.attempt(finish, () => send('reviews/finish', { quarter: review.quarter }, 'The access review is finished.')));
  return card(
    h('h2', {}, named(review.quarter)),
    h('p', {}, review.overdue ? [late(), ' It was due on '] : 'Due on ', day(review.due_at), '.'),
    h('p', { class: LABEL, id: 'checked' }, checked),
    h('progress', { max: all || 1, value: done, 'aria-labelledby': 'checked' }),
    h('div', { class: BUTTON_ROW }, finish),
    h('p', { class: HINT, id: 'finish-why' }, review.left ? `It can be finished once everybody has an answer. ${review.left} to go.` : 'Everybody has an answer. Once it\u2019s finished, nothing in it can be changed.'));
}

export async function reviewsPage(tools) {
  if (!tools.on) return ['Access review', empty('There are no access reviews here, or your role can\u2019t see them')];
  let found = await tools.api('reviews');
  const box = h('div');
  const send = async (path, body, said, focus) => {
    found = await tools.api(path, body);
    tools.changed(found.current);
    if (path === 'reviews/finish') tools.notify(said);
    else tools.announce(said);
    await tools.render();
    if (focus) document.getElementById(focus)?.focus();
  };
  const review = found.current;
  box.append(...[
    h('p', {}, 'Once a quarter, an owner checks everybody who can sign in: keep them, or remove them. Removing switches them off and ends their sign-ins at once.'),
    review.done_at
      ? [card(h('h2', {}, named(review.quarter)), h('p', {}, badge('good', 'good', 'Finished'), ' By ', tools.person(review.done_by), ', ', tools.when(review.done_at), '. ', tally(review))), decided(review, tools)]
      : [progress(review, send, tools), h('h2', {}, 'People'), h('ul', { class: `${ITEMS} grid grid-cols-[repeat(auto-fill,minmax(min(320px,100%),1fr))] gap-3` }, review.people.map((one) => personCard(one, review.quarter, send, tools)))],
    h('h2', {}, 'Earlier reviews'),
    found.past.length ? found.past.map((old) => h('details', { key: `review-${old.quarter}`, class: CARD },
      h('summary', {}, h('strong', {}, named(old.quarter)), ' ', old.missed ? badge('bad', 'bad', 'Not finished') : badge('good', 'good', 'Finished')),
      h('p', {}, old.done_at ? ['Finished by ', tools.person(old.done_by), ', ', tools.when(old.done_at), '. ', tally(old)] : ['It was due on ', day(old.due_at), '. The next quarter began first.']),
      decided(old, tools))) : empty('None yet'),
  ].flat(Infinity));
  return ['Access review', box];
}
