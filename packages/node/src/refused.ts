/** Throw this from a tool when it says no and has changed nothing. The words are read by the model. */
export class Refused extends Error {
  override name = 'Refused'
}
