/** What the service answers about itself: a link into its dashboard, and its alerts. */
import { ServiceError } from './errors.js'
import { isObject } from './json.js'

/** Lets whoever has it in, one time. Don't log it. */
export interface DashboardLink {
  url: string
  /** How long it works. */
  seconds: number
}

/** Fixed words and numbers, never a user's text. */
export interface Alert {
  /** What kind of alert. */
  id: string
  /** "critical" or "warning". */
  level: string
  title: string
  says: string
}

/** An alert that couldn't be sent so far. */
export interface UnsentAlert extends Alert {
  /** "no_answer", or "http_" and the status. */
  why: string
  /** How often it was tried. */
  tries: number
}

export interface AlertCheck {
  /** What holds now. */
  found: Alert[]
  /** What this check sent. */
  sent: Alert[]
  /** What holds now and couldn't be sent so far. */
  notSent: UnsentAlert[]
}

const unexpected = (what: string): ServiceError => new ServiceError(`The service sent something unexpected (${what})`, 200)

export function toDashboardLink(sent: unknown): DashboardLink {
  if (!isObject(sent) || typeof sent['url'] !== 'string' || typeof sent['seconds'] !== 'number') throw unexpected('link')
  return { url: sent['url'], seconds: sent['seconds'] }
}

function toAlert(sent: unknown): Alert {
  const { id, level, title, says } = isObject(sent) ? sent : {}
  if (typeof id !== 'string' || typeof level !== 'string' || typeof title !== 'string' || typeof says !== 'string') throw unexpected('alert')
  return { id, level, title, says }
}

function toUnsent(sent: unknown): UnsentAlert {
  const { why, tries } = isObject(sent) ? sent : {}
  if (typeof why !== 'string' || typeof tries !== 'number') throw unexpected('alert')
  return { ...toAlert(sent), why, tries }
}

export function toAlertCheck(answer: unknown): AlertCheck {
  const { found, sent, not_sent: notSent } = isObject(answer) ? answer : {}
  if (!Array.isArray(found) || !Array.isArray(sent) || !Array.isArray(notSent)) throw unexpected('alerts')
  return { found: found.map(toAlert), sent: sent.map(toAlert), notSent: notSent.map(toUnsent) }
}
