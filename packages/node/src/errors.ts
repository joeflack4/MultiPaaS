/**
 * The service didn't do what was asked. Every error that {@link Client} gets from the service is one of these.
 *
 * @example
 * ```ts
 * import { ConflictError, NoAnswerError, ServiceError } from 'multipaas'
 *
 * try {
 *   await client.decide(org, id, decision)
 * } catch (error) {
 *   if (error instanceof ConflictError) return 'Somebody else decided already'
 *   if (error instanceof NoAnswerError) return 'Nobody knows whether it arrived. Look at the run again'
 *   if (error instanceof ServiceError) return `The service said ${error.status}`
 *   throw error
 * }
 * ```
 */
export class ServiceError extends Error {
  override name = 'ServiceError'
  /** The HTTP status, if there was an answer. */
  readonly status: number | undefined
  /** For a 422: which fields were wrong. */
  readonly fields: string[] | undefined
  constructor(message: string, status?: number, fields?: string[]) {
    super(message)
    this.status = status
    this.fields = fields
  }
}
/** 401: the app key is wrong. */
export class KeyError extends ServiceError {
  override name = 'KeyError'
}
/** 404: no such run or agent for this company. */
export class NotFoundError extends ServiceError {
  override name = 'NotFoundError'
}
/** 409: the requestId was used for another request, or nothing waits for this decision. */
export class ConflictError extends ServiceError {
  override name = 'ConflictError'
}
/** 422: something in the request is wrong. `fields` says what. */
export class InvalidError extends ServiceError {
  override name = 'InvalidError'
}
/** 429: too many runs in a minute. */
export class TooManyError extends ServiceError {
  override name = 'TooManyError'
}
/** No answer: nobody knows whether the service got the request. */
export class NoAnswerError extends ServiceError {
  override name = 'NoAnswerError'
}
