# Price the turns: checks and where the cost shows

The prices and how to set them are in SKILL.md, "Price the turns, or cost reads zero".

**Then check against a real trace, because the source can be wrong.** The spans say which model actually answered, and a framework default beats anything the README claims:

```python
from collections import Counter
trace = agent.trace(agent.traces(limit=1)[0].trace_id)
print(Counter(s["attributes"].get("llm.model_name") for s in trace.spans
               if s["attributes"].get("openinference.span.kind") == "LLM"))
```

One chat after deploying settles it in a second, and it is the only way to catch an agent priced for the model its docstring names while the SDK runs its own default.

**Where the cost shows.** A trace: `trace.total_input_tokens` / `total_output_tokens` and `trace.total_input_cost` / `total_output_cost` (there is no `total_cost` or `estimated_cost` on a trace). The totals are the sum over the trace's **model calls** — `llm.token_count.prompt` / `completion` on each LLM span, the turn's own figure only when no model call was traced — and cached prompt tokens are counted and priced at the full input price, so the cost is an upper bound for a provider that discounts cache reads. A run: `estimated_cost` and `costed_trial_rate` on its metrics, suite runs and monitor samples alike. A window: `agent.llm_metrics()` → `estimated_cost_usd` per model.

The two keys are per deployment, so two agents on different models each cost correctly, and re-deploying with new prices is what changes them — they are read per turn, not baked into old traces. Re-reading an old window after a price change does not re-cost it.

**Read the model out of the agent before you pick the numbers.** It is not always where you expect:

- the model is usually a constant or an environment variable near the top of the entry script — `MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")`;
- a framework default counts: an `Agent(...)` built with no `model=` runs the SDK's own default, which is a different price from the one in the README;
- an agent with several models — a cheap router and an expensive writer, or a judge of its own — bills at whichever one runs, so price the one that does the volume and say so in a comment;
- a provider-prefixed name (`anthropic/claude-sonnet-5-5`) is LiteLLM routing to that provider, and the price is that provider's.

List prices the CLI knows, USD per million tokens as of 2026-11-04 (`hops agent init` writes them into the script and its deploy hint):

| Model | Input | Output |
|---|---|---|
| `claude-sonnet-5-5` | 2.00 | 10.00 |
| `claude-sonnet-4-5` | 3.00 | 15.00 |

Prices change, so write them where the model is chosen and say when they were taken. A deployment whose model changed and whose prices did not is worse than an unpriced one: it reports a number that is confidently wrong.
