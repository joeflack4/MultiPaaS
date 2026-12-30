# Agent instructions: MultiPaaS

See `README.md` for what this is and how to run it. [docs/releasing.md](docs/releasing.md) has the details and commands for what follows.

## Tests and deploys
- Pull requests run no checks on GitHub, to save Actions minutes (Joe, 2026-12-26). Run the tests that matter for your change on your own computer, then merge.
- GitHub runs the tests on `main`, but not when only docs changed. Look at that run, and fix `main` first if it fails.
- **Ask Joe before every deploy, and wait for his yes** (Joe, 2026-12-26: "ask me to deploy now instead of autodeploy"). Merging to `main` doesn't deploy. Say what has changed since the last deploy, then on his yes run `gh workflow run image.yml --ref main`, watch it, and check the live demo.
- **The one exception:** deploy without asking when you know that another app is waiting on this update. Tell Joe which app.

## Tickets
There are two project boards. This repo is public, so choose the place for each issue before you write it:

| Board | For | Issues are in |
|---|---|---|
| [jf4.dev/multipaas-board](https://jf4.dev/multipaas-board) (project 23) | Features, bugs and ideas. Everybody can read the issues | `joeflack4/MultiPaaS` |
| [jf4.dev/multipaas-private-board](https://jf4.dev/multipaas-private-board) (project 37) | Open security weaknesses, and accounts, hosting and client setup | `joeflack4/MultiPaaS-private` |

- When unsure, use the private one: an issue can move from there to here by writing it again, but what was public stays known.
- Pull requests, commits, comments and run logs here are public too. Don't describe an open weakness in them, and don't name or describe a client's business.
- When you start work on a GitHub issue, set its project board Status to "In Progress".
- When it is merged or closed, set its Status to "Done".
- Push your work and merge your own PRs once your local tests pass, unless Joe asked otherwise. Changes to sign-in, account deletion, secrets or personal data get a separate review by another agent before merging.
