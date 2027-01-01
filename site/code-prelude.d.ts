// Names that the docs' TypeScript examples use without declaring them. Read by scripts/check_code.mjs
declare const org: string
declare const userId: string
declare const requestId: string
declare const message: string
declare const passKey: string
declare const client: import('multipaas').Client
declare const run: import('multipaas').Run
declare const pool: import('pg').Pool
declare const app: import('express').Express
declare function findOrder(org: string, order: string): Promise<object>
declare function orderExists(org: string, order: string): Promise<boolean>
declare function wasRefundedBy(org: string, run: string): Promise<boolean>
declare function show(title: string, evidence: import('multipaas').Fact[]): Promise<void>

// The help assistant
declare const revision: string
declare const markdown: string
declare const signedIn: (req: import('express').Request) => { org: string; user: string; staff: boolean }
