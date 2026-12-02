# A2A

## A2A discovery: hostname, public card, gRPC

Where the administrator set up agent hostnames, an agent is reached at `https://<deployment>-<serving id>.<domain>` and its card at `/.well-known/agent-card.json` there; the manifest's `a2a.hostname` names it, or `a2a.hostname_off` says why there is none.
`deploy_agent(..., public_card=True)` (CLI `--public-card`) lets anyone read that card without a credential, when the cluster allows public cards; every other request still needs the API key, and a redeploy that omits it keeps the setting.
A Standard-mode agent on such a cluster also serves A2A over gRPC at `<host>:443`, listed on the card; nothing to do in the agent code.

## Calling another agent

An agent calls another agent of the project by its deployment name, or any A2A agent by URL, and can hand it to the model as a tool:

```python
from hopsworks_agents.protocol import remote_agent

pricing = remote_agent("pricing-assistant")  # or "https://host/..." with headers={...}

quote = await pricing.ask("Price 3 units of SKU-42")  # inside a handler
tools = [pricing.as_tool("langgraph", description="Quote a price. Give items and quantities.")]
```

Use `ask` (or the tool) in a handler: the remote task is recorded, so a turn replayed after `ctx.interrupt` follows the task it opened instead of asking again, and a question the remote agent asks pauses this agent's turn with the same question.
A failed remote task raises `RemoteAgentError`; the tool returns a sentence instead.
`headers=` go only to the address named (add `credential_hosts=[...]` for an agent whose API is on another host).
The tool has a second argument, `earlier`, that the model sets only when the tool's reply asks which earlier request a reworded call repeats.
`A2AConfig(delegation_timeout=...)` bounds how long a call waits (an hour by default).
