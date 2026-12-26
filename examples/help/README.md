# The help pages, to try

A made-up app (Benchtop, booking for a shared workshop) that shows the robot, the help desk and the documentation pages.
Every `/api/help/...` route is a fake with invented data: no model, no database, nothing to install.

```sh
node examples/help/server.mjs          # http://localhost:3300   (PORT changes it)
node --test tests/test_help_pages.mjs  # the Markdown renderer
```

The page is served with `Content-Security-Policy: default-src 'self'; style-src 'self'`.

Ask the robot these to see each state:

| Ask | What happens |
|---|---|
| a question about booking, refunds, hours or memberships | an answer with sources |
| "refund to the moon" | not covered |
| "write a poem" | refused |
| "break" | failed, with the closest pages |
| "slow" | still working at first |
| "forever" | gives up after a minute |
| "busy" | too many questions |
