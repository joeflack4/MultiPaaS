# Changelog of multipaas for Node

While it's 0.x, a new middle number can break things.

## 0.2.0 (2026-12-29)

Much stricter types, and arguments that are checked. What goes over the wire is the same, so it works with the same services.

**New**

- **Schemas for a tool's arguments,** from any library that follows [Standard Schema](https://standardschema.dev), such as Zod, Valibot or ArkType: `read(name, schema, use)` and `change(name, schema, use)`. The function gets the types from the schema. Arguments that don't fit get a 422 with the reason, and nothing runs.
- **Evidence gets the same checked arguments** as its tool. If they don't fit, the service gets that as a fact that is against the use.
- **`run.textDeletedAt`,** for a run whose text was deleted.
- **A pool of `pg`** gives a change its real type of connection, `PoolClient`.
- Examples in the comments of everything public, so that your editor shows them.

**Changed, so check your code**

- **Arguments without a schema are `unknown`,** and no longer `any`. Add a schema, or check each one.
- **`Run` is a union, split by `status`.** Look at `status` before you use `approval`, `outcome` or `endedAt`.
- **`run.steps` has types,** and its names are now written as elsewhere: `tokensIn`, `tokensOut`, `costUsd`, `appStatus`, and `waitedSeconds` for `waited_s`. A kind that this version doesn't know is `{ kind: 'other', sent }`.
- **Evidence needs its tool to be registered first.** An unknown name doesn't compile, and throws a TypeError when the app starts.
- **`check` has to return `{ confirmed: boolean, detail?: string }`,** and a tool can't return a list. Both compile no longer.
- **An answer of the service that isn't a run** is a `ServiceError` that names the field.
- **The type `Tool<Tx>` is now `Tool<Args, Tx>`.** `Evidence` has `Args` too.

## 0.1.0 (2026-12-23)

The first version: the client and the tools.
