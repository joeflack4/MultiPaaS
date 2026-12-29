/** Checks a tool's arguments with a schema from any library that follows Standard Schema: Zod, Valibot, ArkType and others. */
import { isObject } from './json.js'
import { Refused } from './refused.js'

/**
 * The [Standard Schema](https://standardschema.dev) interface, version 1. Schemas of Zod 3.24+, Valibot 1+, ArkType 2+ and others have it,
 * so you never write one of these yourself. The types are copied here, as the standard suggests, so that this package needs nothing else.
 */
export interface StandardSchemaV1<Input = unknown, Output = Input> {
  readonly '~standard': StandardSchemaV1.Props<Input, Output>
}

export declare namespace StandardSchemaV1 {
  export interface Props<Input = unknown, Output = Input> {
    readonly version: 1
    readonly vendor: string
    readonly validate: (value: unknown) => Result<Output> | Promise<Result<Output>>
    readonly types?: Types<Input, Output> | undefined
  }
  export type Result<Output> = SuccessResult<Output> | FailureResult
  export interface SuccessResult<Output> {
    readonly value: Output
    readonly issues?: undefined
  }
  export interface FailureResult {
    readonly issues: ReadonlyArray<Issue>
  }
  export interface Issue {
    readonly message: string
    readonly path?: ReadonlyArray<PropertyKey | PathSegment> | undefined
  }
  export interface PathSegment {
    readonly key: PropertyKey
  }
  export interface Types<Input = unknown, Output = Input> {
    readonly input: Input
    readonly output: Output
  }
  export type InferOutput<Schema extends StandardSchemaV1> = NonNullable<Schema['~standard']['types']>['output']
}

/** A schema for a tool's arguments. What comes out of it has to be an object. */
export type ArgumentsSchema = StandardSchemaV1<unknown, object>

/** Schemas are objects in most libraries, and functions in ArkType. */
export function isSchema(value: unknown): value is ArgumentsSchema {
  if ((typeof value !== 'object' && typeof value !== 'function') || value === null || !('~standard' in value)) return false
  const standard = value['~standard']
  return isObject(standard) && standard['version'] === 1 && typeof standard['validate'] === 'function'
}

const MAX_ISSUES = 5

/** What the schema makes of the arguments. If they're wrong it throws Refused, with words that help the model to correct them. */
export async function checkArguments(schema: ArgumentsSchema, sent: Record<string, unknown>): Promise<object> {
  const result = await schema['~standard'].validate(sent)
  if (result.issues) throw new Refused(`Wrong arguments: ${result.issues.slice(0, MAX_ISSUES).map(describe).join('; ')}`)
  if (!isObject(result.value)) throw new TypeError("The schema of a tool's arguments has to give an object")
  return result.value
}

function describe({ message, path = [] }: StandardSchemaV1.Issue): string {
  const where = path.map((part) => String(typeof part === 'object' ? part.key : part)).join('.')
  return where ? `${where}: ${message}` : message
}
