/**
 * Throw this from a tool when it says no and has changed nothing. The words are read by the model.
 *
 * Any other error means that nobody knows whether something was changed, and then the service doesn't try again.
 *
 * @example
 * ```ts
 * if (order.refunded) throw new Refused('It was refunded already')
 * ```
 */
export class Refused extends Error {
  override name = 'Refused'
}
