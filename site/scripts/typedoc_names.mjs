/** A TypeDoc plugin: an argument that the source takes apart, such as `{ url, appKey }`, is shown as `options`. */
import { Converter } from 'typedoc'

export function load(app) {
  app.converter.on(Converter.EVENT_CREATE_PARAMETER, (_, parameter) => {
    if (parameter.name === '__namedParameters') parameter.name = 'options'
  })
}
