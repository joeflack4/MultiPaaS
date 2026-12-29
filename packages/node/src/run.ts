/** What a run looks like, and the check that what the service sent is one. */
import { ServiceError } from './errors.js'
import { isObject } from './json.js'

/** Stricter modes for one run: tool name to "ask" or "off". They never loosen what the agents file says. */
export type ToolModes = Readonly<Record<string, 'ask' | 'off'>>

/** One fact for or against the use of a tool, from the app's own data. */
export interface Fact {
  /** What was looked at, such as "It wasn't refunded before". */
  check: string
  ok: boolean
  /** What was found. A person who has to approve sees it, and so does the model if `ok` is false. */
  detail: string
}

/** What a person has to decide. */
export interface Approval {
  id: string
  tool: string
  /** The tool's title from the agents file, to show to the person. */
  title: string
  /** What the model wants to use the tool with. */
  arguments: Record<string, unknown>
  /** What the app found that supports this. Show it to the person. */
  evidence: Fact[]
}

/** What every step has. */
export interface StepBase {
  /** 1 for the first step. */
  n: number
  at: string
}

/** The model was asked what to do next. */
export interface ModelStep extends StepBase {
  kind: 'model'
  /** The model that answered. Null in runs from before this was kept. */
  model: string | null
  /** True: a backup answered, because the first model didn't. */
  backup: boolean | null
  tokensIn: number
  tokensOut: number
  costUsd: number
  /** What the model wrote beside its tool calls. It isn't the answer, and nothing has checked it. */
  text: string | null
  ms: number | null
}

/** The model wanted to use a tool. `rule` says what the service made of that. */
export interface ToolStep extends StepBase {
  kind: 'tool'
  tool: string
  /** Null if they were so wrong that they weren't kept. */
  arguments: Record<string, unknown> | null
  rule: string
  /**
   * True: a rule didn't allow it, or the app refused a change. A read that the app refused, or a use without an answer, isn't `refused`: it has
   * `{ error }` in `result`.
   */
  refused: boolean
  /** What the tool returned, or `{ error }`. */
  result: Record<string, unknown>
  /** Only if some of the facts were against it. What a person was shown is in the step of kind "approval". */
  evidence: Fact[]
  /** The app's HTTP status, if it said no. */
  appStatus: number | null
  ms: number | null
}

/** A person decided. */
export interface ApprovalStep extends StepBase {
  kind: 'approval'
  tool: string
  arguments: Record<string, unknown>
  evidence: Fact[]
  approved: boolean
  /** Why a person was asked. */
  rule: string | null
  /** Who decided, as the app sent it. */
  by: string
  /** How long the run waited for them. */
  waitedSeconds: number | null
}

/** The model wanted to end the work with this outcome. */
export interface FinishStep extends StepBase {
  kind: 'finish'
  outcome: string
  rule: string
  /** True: the work had to go on, for example because the app's own check didn't agree. */
  refused: boolean
  /** Why it was refused. */
  detail: string | null
}

/** Does the message belong with this agent? Only for agents with a `scope`. */
export interface ScopeStep extends StepBase {
  kind: 'scope'
  /** Null: it couldn't be checked. */
  belongs: boolean | null
  rule: string
  costUsd: number
  ms: number | null
}

/** A step that this version of the package doesn't know, as the service sent it. */
export interface OtherStep extends StepBase {
  kind: 'other'
  sent: Record<string, unknown>
}

/**
 * One thing that happened in a run. Look at `kind` first.
 *
 * @example
 * ```ts
 * const refused = run.steps.filter((step) => step.kind === 'tool' && step.refused)
 *
 * for (const step of run.steps) {
 *   if (step.kind === 'approval') console.log(`${step.by} said ${step.approved ? 'yes' : 'no'} to ${step.tool}`)
 * }
 * ```
 */
export type Step = ModelStep | ToolStep | ApprovalStep | FinishStep | ScopeStep | OtherStep

/** What every run has, whatever its status. */
export interface RunBase {
  id: string
  /** The client's name, as in the service's AGENTS_CLIENT. */
  client: string
  orgId: string
  /** Who asked. Empty once the run's text is deleted. */
  userId: string
  requestId: string
  agent: string
  agentVersion: string
  model: string
  /** What the user asked. Empty once the run's text is deleted. */
  message: string
  /** How often the model said that it was done when it wasn't. */
  refusedClaims: number
  steps: Step[]
  modelCalls: number
  tokensIn: number
  tokensOut: number
  costUsd: number
  createdAt: string
  updatedAt: string
  /** The stricter modes that were asked for this run. */
  tools: ToolModes
  /** When its text was deleted, or null. Then `answer` is null, and `userId`, `message` and `steps` are empty. */
  textDeletedAt: string | null
}

/** It's working. Ask again, for example with `client.get(org, run.id, { wait: 20 })`. */
export interface RunningRun extends RunBase {
  status: 'running'
  /** For a moment after a decision, this can still be what was just decided. So go by `status`, not by this. */
  approval: Approval | null
  reason: null
  outcome: null
  answer: null
  confirmed: null
  endedAt: null
}

/** A person has to decide about `approval`. */
export interface WaitingRun extends RunBase {
  status: 'waiting_for_approval'
  approval: Approval
  reason: null
  outcome: null
  answer: null
  confirmed: null
  endedAt: null
}

/** It ended with an outcome. That can also be that it couldn't do the work, or "refused". */
export interface DoneRun extends RunBase {
  status: 'done'
  approval: null
  reason: null
  /** One of the agent's outcomes in the agents file, or "refused" if the message didn't belong with this agent. */
  outcome: string
  /** Null only if the run's text was deleted. */
  answer: string | null
  /** Did the app's own check agree that the work was done? Null: there was nothing to check. */
  confirmed: boolean | null
  endedAt: string
}

/** It ended without an outcome. A change may have been made before that: `steps` shows which. */
export interface UnfinishedRun extends RunBase {
  /** "stopped": by a person. "failed": anything else, such as a limit or a model that can't be reached. */
  status: 'failed' | 'stopped'
  approval: null
  /** Why. Null only if the run's text was deleted. */
  reason: string | null
  outcome: string | null
  answer: string | null
  confirmed: boolean | null
  endedAt: string
}

/**
 * A run, as it was when the service answered. Look at `status` first: TypeScript then knows what else there is.
 *
 * @example
 * ```ts
 * switch (run.status) {
 *   case 'running':
 *     return 'Still working'
 *   case 'waiting_for_approval':
 *     return run.approval.title // Always there in this status
 *   case 'done':
 *     return `${run.outcome}: ${run.answer}`
 *   case 'failed':
 *   case 'stopped':
 *     return run.reason
 * }
 * ```
 */
export type Run = RunningRun | WaitingRun | DoneRun | UnfinishedRun

/** Only the field's name: what was sent can be a user's text. */
const unexpected = (what: string): ServiceError => new ServiceError(`The service sent something unexpected (${what})`, 200)

const isString = (value: unknown): value is string => typeof value === 'string'
const isNumber = (value: unknown): value is number => typeof value === 'number'
const isBoolean = (value: unknown): value is boolean => typeof value === 'boolean'
const isNull = (value: unknown): value is null => value === null
const isList = (value: unknown): value is unknown[] => Array.isArray(value)
const isModes = (value: unknown): value is ToolModes => isObject(value) && Object.values(value).every((mode) => mode === 'ask' || mode === 'off')

type Read = <T>(name: string, is: (value: unknown) => value is T) => T
/** Reads the fields of `sent`, and throws if one isn't what it should be. */
function reader(sent: unknown, what: string): { need: Read; maybe: <T>(name: string, is: (value: unknown) => value is T) => T | null } {
  if (!isObject(sent)) throw unexpected(what)
  const need: Read = (name, is) => {
    const value = sent[name]
    if (!is(value)) throw unexpected(`${what}.${name}`)
    return value
  }
  /** Null if it's null or missing, as from a service of another version. */
  return { need, maybe: (name, is) => (sent[name] === undefined || sent[name] === null ? null : need(name, is)) }
}

function toFact(sent: unknown): Fact {
  const { need } = reader(sent, 'evidence')
  return { check: need('check', isString), ok: need('ok', isBoolean), detail: need('detail', isString) }
}

function toApproval(sent: unknown): Approval {
  const { need, maybe } = reader(sent, 'approval')
  return { id: need('id', isString), tool: need('tool', isString), title: need('title', isString), arguments: need('arguments', isObject),
    evidence: (maybe('evidence', isList) ?? []).map(toFact) }
}

/** A known kind of step, or null. */
function knownStep(sent: Record<string, unknown>, base: StepBase): Step | null {
  const { need, maybe } = reader(sent, 'steps')
  const ms = (): number | null => maybe('ms', isNumber)
  const evidence = (): Fact[] => (maybe('evidence', isList) ?? []).map(toFact)
  switch (sent['kind']) {
    case 'model':
      return { ...base, kind: 'model', model: maybe('model', isString), backup: maybe('backup', isBoolean), tokensIn: need('tokens_in', isNumber), tokensOut: need('tokens_out', isNumber),
        costUsd: need('cost_usd', isNumber), text: maybe('text', isString), ms: ms() }
    case 'tool':
      return { ...base, kind: 'tool', tool: need('tool', isString), arguments: maybe('arguments', isObject), rule: need('rule', isString),
        refused: need('refused', isBoolean), result: need('result', isObject), evidence: evidence(), appStatus: maybe('app_status', isNumber), ms: ms() }
    case 'approval':
      return { ...base, kind: 'approval', tool: need('tool', isString), arguments: need('arguments', isObject), evidence: evidence(),
        approved: need('approved', isBoolean), rule: maybe('rule', isString), by: need('by', isString), waitedSeconds: maybe('waited_s', isNumber) }
    case 'finish':
      return { ...base, kind: 'finish', outcome: need('outcome', isString), rule: need('rule', isString), refused: need('refused', isBoolean),
        detail: maybe('detail', isString) }
    case 'scope':
      return { ...base, kind: 'scope', belongs: maybe('belongs', isBoolean), rule: need('rule', isString), costUsd: need('cost_usd', isNumber), ms: ms() }
    default:
      return null
  }
}

function toStep(sent: unknown): Step {
  if (!isObject(sent)) throw unexpected('steps')
  const { need } = reader(sent, 'steps')
  const base: StepBase = { n: need('n', isNumber), at: need('at', isString) }
  const other: OtherStep = { ...base, kind: 'other', sent }
  try {
    return knownStep(sent, base) ?? other
  } catch {
    return other // Steps are a record to look at. One that is odd mustn't hide the whole run
  }
}

/** The run in the service's answer. Throws a ServiceError if it isn't one. Fields that a newer service adds are left out. */
export function toRun(sent: unknown): Run {
  const { need, maybe } = reader(sent, 'run')
  const base: RunBase = {
    id: need('id', isString), client: need('client', isString), orgId: need('org_id', isString), userId: need('user_id', isString),
    requestId: need('request_id', isString), agent: need('agent', isString), agentVersion: need('agent_version', isString),
    model: need('model', isString), message: need('message', isString), refusedClaims: need('refused_claims', isNumber),
    steps: need('steps', isList).map(toStep), modelCalls: need('model_calls', isNumber), tokensIn: need('tokens_in', isNumber),
    tokensOut: need('tokens_out', isNumber), costUsd: need('cost_usd', isNumber), createdAt: need('created_at', isString),
    updatedAt: need('updated_at', isString), tools: maybe('tools', isModes) ?? {}, textDeletedAt: maybe('text_deleted_at', isString),
  }
  const approval = (): Approval | null => (maybe('approval', isObject) ? toApproval(need('approval', isObject)) : null)
  const open = { reason: null, outcome: null, answer: null, confirmed: null, endedAt: null }
  const status = need('status', isString)
  switch (status) {
    case 'running':
      return { ...base, ...open, status, approval: approval() }
    case 'waiting_for_approval':
      return { ...base, ...open, status, approval: toApproval(need('approval', isObject)) }
    case 'done':
      return { ...base, status, approval: need('approval', isNull), reason: null, outcome: need('outcome', isString), answer: maybe('answer', isString),
        confirmed: maybe('confirmed', isBoolean), endedAt: need('ended_at', isString) }
    case 'failed':
    case 'stopped':
      return { ...base, status, approval: need('approval', isNull), reason: maybe('reason', isString), outcome: maybe('outcome', isString),
        answer: maybe('answer', isString), confirmed: maybe('confirmed', isBoolean), endedAt: need('ended_at', isString) }
    default:
      throw unexpected('run.status')
  }
}
