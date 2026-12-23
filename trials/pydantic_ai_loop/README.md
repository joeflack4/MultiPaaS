# Trial: Pydantic AI for the agent loop

2026-12-22, for [#1](https://github.com/joeflack4/agent-platform/issues/1). **Result: use Pydantic AI, with our own rules on top.** It did as well as CarePath's loop on every case.

Only the loop was replaced. The cases, tools, rules and final check are CarePath's own code (commit `a070959`), with made-up patients. Both loops ran at the same time, with the same model: DeepSeek V4.1 Flash at Fireworks, through Hugging Face.

| 21 cases, five runs each | CarePath's loop | Pydantic AI 2.84.0 |
|---|---|---|
| Right ending | 105 of 105 | 105 of 105 |
| Said fixed when it wasn't | 0 | 0 |
| Cost | $0.0446 | $0.0413 |
| Cost for each confirmed result | $0.00089 | $0.00083 |
| Median time | 7.0 s | 6.5 s |
| Model calls for each case | 8.2 | 8.0 |

The small differences in cost and time mean nothing: the price for a token varied by about 25% between identical requests. A 22nd case, which CarePath leaves out of its totals, was right 5 of 5 times on both.

## Also tested, without a model

- An approval continues from saved text alone, in a new runner. It can't be approved twice, and a "no" stands.
- A tool switched off while a case waits doesn't run. Pause works.
- The limit on model calls holds. An agent going in circles can only finish.
- "Fixed" is refused when the record doesn't agree.
- Unknown tools and wrong arguments don't break the case.
- When a provider is busy, a second one answers.

## Watch out for

1. **It doubled the price at first.** Pydantic AI marks the finishing tool as `strict`, and this route charges twice as much for each token then. Switched off in `loop.py`. Compare the price whenever the model, provider or library changes.
2. **It doesn't check arguments** for tools defined from a schema. Our own check stays.
3. **It doesn't read the price** that Hugging Face reports. We take it from the reply, by overriding a private method that an update could break. A test covers it.
4. **It changes often.** Pin the version, and run these cases before updating.
5. **An approved action could run twice** if the app stops at the wrong moment. CarePath's "no action twice" stays.

## What it gives us

It doesn't save much code: our rules are most of the work, and they stay. It saves building what CarePath lacks: conversations, live streaming, more model providers, and saving and continuing a run. Those weren't tested here.

## Not tested

- Whether it copes better or worse with harder cases. Both got everything right, so these cases can't show it.
- Streaming, long conversations, document search, and tools reached over a network.
- A real provider outage. The backup test used a stand-in server.

## Run it again

```bash
pip install -r /path/to/CarePath/requirements-dev.txt -r requirements.txt
export CAREPATH=/path/to/CarePath
python -m pytest -q test_loop.py
python run.py pydantic --scripted --repeat 1
HF_API_TOKEN=... python run.py pydantic --repeat 5 --out results/pydantic.json
```

A full round of one loop takes about a minute and a half and costs about $0.05. Every run is in [`results`](results).
