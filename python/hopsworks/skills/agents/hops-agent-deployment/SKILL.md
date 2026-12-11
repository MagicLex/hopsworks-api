---
name: hops-agent-deployment
description: Use when writing and deploying an interactive agent (LangGraph, LlamaIndex, OpenAI Agents, Claude Agent SDK or plain Python) as a served Hopsworks agent deployment, or when talking to one from Python. Auto-invoke for "deploy my agent", "make my agent chat-ready in Hopsworks", AgentApp, the hopsworks agent protocol, agent tracing or memory, `hops agent`, or `project.get_agent_serving()`. Input an entry script; output a served, chat-ready agent deployment.
---

# Hopsworks Agent Deployments

An agent deployment is a **server-only deployment with no model attached**: you ship an entry script (or a package) and Hopsworks runs it as a service. The agent *is* the **inference pipeline** of the AI system: it usually skips the training pipeline and calls a foundation LLM, and if it needs RAG it reads context from the feature store (write the RAG features in a separate **feature pipeline** — see hops-features). Agents can be created from HopsFS or from a Git repository, like apps. For a scheduled, non-interactive coding agent use **hops-agent-task**; for a model-backed predictor use **hops-online-inference**; to evaluate and improve a deployed agent use **hops-agent-evals**.

Start with a deterministic **LLM workflow** (a fixed sequence of steps) and only graduate to an autonomous agent when the task is open-ended enough to require runtime planning over tools. Workflows are cheaper, lower-latency, and easier to make reliable.

## Contract
- **Input:** an entry script (a `.py` file, or a directory containing a `pyproject.toml`) that builds an `AgentApp`, from HopsFS or from a Git repository.
- **Output:** a served agent deployment: chat-ready in the Hopsworks UI, traced, reachable from Python with `agent.chat()`.
- **Pre-condition:** auth + serving reachable; the agent name and environment are valid (`[A-Za-z0-9_-]+`); the environment is cloned from `python-agent-pipeline` (it carries `hopsworks_agents.protocol` and the `agents` extra).

## Smoke-test (cheap pre/post-flight)

```bash
hops agent list                  # what agents exist (confirms auth + serving reachable)
hops agent info myagent         # status, URL, git source and commit
hops agent logs myagent         # startup and request errors land here
```

## Ask the user (only when state is ambiguous)
- **Source.** A local script uploaded to HopsFS, or a Git repository (branch, and whether to auto-redeploy on push).
- **Evaluation.** Whether the agent will be evaluated against a sandboxed suite while serving customers (`eval_per_request=True` and tools that check `in_evaluation()`), or in a deployment of its own (`EVAL_MODE=true`).

## Choose the framework

Every agent is built on a framework: pick the one that fits the task, say which and why in one line, and do not ask.
Use what the user named, or what their existing code already uses; otherwise:

| The task | Framework | `framework=` |
|---|---|---|
| Fixed steps, branches, approvals, several agents sharing state, any model provider | LangGraph | `langgraph` |
| Answering from documents or indexes: retrieval, query engines, RAG | LlamaIndex | `llamaindex` |
| One tool-calling agent, or a few specialists handing off, on OpenAI models | OpenAI Agents SDK | `openai_agents` |
| Open-ended work in files, a shell, code or skills, planned at run time | Claude Agent SDK | `claude_agents` |
| One model call or a fixed two or three steps, where a framework adds nothing | plain Python | `custom` |

The model provider narrows it: `openai_agents` needs an OpenAI key and `claude_agents` an Anthropic key or the Claude login.
`custom` is a choice with a reason, never the result of not choosing: an agent with tools and a loop written by hand has no tracing instrumentation, no tool chips and nothing to register the memory tools with.
The framework goes in two places: `AgentApp(framework=...)` in the code and the deployment's config (see **Framework and chat contract** below).

## Every agent has memory

An agent you write has all three tiers unless the user asks for a stateless one:

| Tier | What it is | Read or written in the handler |
|---|---|---|
| Working memory | the turns of this conversation, verbatim | `ctx.history` in the messages |
| Short-term memory | older turns folded into a rolling summary | `ctx.system_context()` in the system prompt |
| Long-term memory | facts kept across conversations, and search over earlier ones | `memory_tools(framework)` in the tool list |

**Configure memory on the deployment, not in the code.** Leave `memory=` off `AgentApp`: `AgentApp` then applies the deployment's policy, and `deploy_agent` gives an agent with no stored policy one with every tier on.
That keeps one switch for it: the deployment form, `deploy_agent(memory=DeploymentMemoryConfig(...))`, or `deploy_agent(memory=False)` for a stateless agent.
`hops agent create` has no memory option (its `--memory` is the pod's memory limit in MB): use the SDK or the form to name a summarizer or switch memory off.
A store built in code wins over all three, so `memory=False` would not stop it recording; build one only for an option the policy has no field for (a custom embedder or vector store, state caps), and then `memory=None` on `AgentApp` is what makes it stateless.

Naming the summarizer when the agent's model is not the provider's public API: `hops skills info hops-agent-deployment references/memory-summarizer.md`.

**The handler still reads it.** Write the three reads in the table: the summary in the system prompt, the history in the messages, the memory tools in the tool list.
Memory switched on records turns; only the handler can put them in a prompt, and a store that is never read remembers nothing.
The smallest agent with every hook in place, to copy from, is [references/minimal-memory-agent.md](references/minimal-memory-agent.md).

**A harness** (`claude_agents`) manages its own context inside a run: it holds the tool calls and compacts when the window fills.
Between turns it keeps the conversation as well, in a session kept on HopsFS (`Resources/agent_sessions/<deployment id>/`): spread `ctx.claude_session().options` into the `ClaudeAgentOptions` of the `query()` that answers the user, and it resumes the conversation's session after a restart or a scale to zero too.
Put `ctx.history` in the prompt only when the session's `resumed` is false, since a resumed session already holds the earlier turns; `ctx.system_context()` still goes in the system prompt and the memory tools on an in-process MCP server.
Give a nested `query()` (an analyst the coordinator calls as a tool) no session options: it is a run of its own, not the conversation.
The worked example is in [references/claude-agent-sdk-memory.md](references/claude-agent-sdk-memory.md).

## Write the entry script

Build the agent with the framework of your choice and wrap it in `AgentApp` from `hopsworks_agents.protocol`. `AgentApp` is a FastAPI app that speaks **AG-UI**, the open agent–user interaction protocol, plus Hopsworks' extensions: the chat panel detects it from its manifest, `/v1/run` (AG-UI runs) and `/v1/chat` (one JSON reply) are served, health and readiness probes exist, CORS is on, and when tracing is enabled on the deployment the library wires OpenTelemetry itself. The same app is also an A2A 1.0 agent (the Agent Card at `/.well-known/agent-card.json`, JSON-RPC at `/a2a`, REST under `/a2a/rest`), so another agent or any A2A client can call it with the same credential; `a2a=False` switches that off. The script runs as a program in the pod, so serve the app on port 8080 in its main block.

`hops agent init <name> --reads <fg[:version]>...` writes a first `agents/<name>/agent.py` over feature groups (Anthropic SDK, traced tool and LLM spans, a bounded Trino aggregate and a primary-key lookup per group, this main block): edit it instead of starting from a blank file. For an external feature group (a mounted data source) the generated tool takes columns, filters, grouping and metrics, not SQL: it reads the group through the Query Service and aggregates up to 100,000 rows in pandas; a larger source is ingested first (`hops fg ingest`). Its model is called through the project's LLM gateway with the project's API key, no provider key, when `hops llm gateway status` shows `Access: on`; otherwise init says why. `--key-secret <secret>` uses the user's own provider key instead.

```python
# my_agent.py
from hopsworks_agents.protocol import AgentApp, AgentError, memory_tools
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

SYSTEM_PROMPT = "You answer catalogue questions and handle refunds."

agent_app = AgentApp(
    name="Support agent",
    description="Answers catalogue questions and handles refunds.",
    framework="langgraph",                 # picks the tracing instrumentation
    # No memory= here: the deployment's policy configures it (every tier by default).
    welcome_message="Ask about the music catalogue.",
    suggested_prompts=["What albums do you have by Prince?"],
    tool_events=True,                      # tool calls show as progress chips in the chat
)

my_tools = []                              # the agent's own tools

# Built once. No checkpointer: the conversation is read from memory each turn.
graph = create_react_agent(
    ChatOpenAI(model="gpt-6"),
    [*my_tools, *memory_tools("langgraph")],
)


@agent_app.stream                          # one handler serves /v1/run and /v1/chat
async def stream(request, ctx):
    if not request.text:
        raise AgentError("The message cannot be empty.", status_code=400)
    system = SYSTEM_PROMPT + await ctx.asystem_context()   # summary + stored facts
    messages = [
        {"role": "system", "content": system},
        *await ctx.ahistory(),                             # the turns since the last fold
        *request.to_framework_messages(),                  # this turn's message
    ]
    events = graph.astream_events({"messages": messages}, version="v2")
    async for delta in ctx.stream_langchain(events):   # text deltas out, tool calls as chips
        yield delta


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(agent_app, host="0.0.0.0", port=8080)
```

What matters in the handler (the request, the awaited memory reads, `@chat` and `@stream`, tracing, memory, embedding models, documents, evaluation-safe writes): `hops skills info hops-agent-deployment references/handler.md`.

## Ask a person before acting

For an action that needs a person's approval (a refund, a deletion, sending an email), call `answer = ctx.interrupt("Refund 40 EUR?", key="refund-42", response_schema={...})` before the action. The run pauses with an AG-UI interrupt; the chat panel shows the question and the person's answer resumes the turn, which runs again from the start and gets `answer` (`answer.cancelled`, `answer.payload`). Everything before the call runs twice, so it must not act. In evaluation, the task context's `interrupt_answers` (question id to payload) answers on the trial's behalf; unanswered questions are cancelled. See the protocol README's human-in-the-loop section.

Long-term memory and whose it is (the request's subject, `rebind_subject`, why `identify` does not bind, `has_subject`), reading back what an agent remembers and searching its memory: `hops skills info hops-agent-deployment references/memory.md`. Streaming, multimodal content, progress events and the structure graph: the protocol README, `python/hopsworks_agents/protocol/README.md`.

## Deploy — CLI (preferred for local sources)

```bash
hops agent create my_agent.py --name myagent \
  --requirements requirements.txt --env myagent \
  --framework langgraph --chat-contract hopsworks [--memory 3072]
hops agent start myagent                       # waits for RUNNING
hops agent info myagent                        # status + URL
hops agent logs myagent                        # follow startup / errors
hops agent stop myagent
hops agent delete myagent --yes
```

A deployment's name is lowercase letters and digits only, starting with a letter (it is part of the inference URL and names the Kubernetes resources), so an entry named `my_agent.py` or `MyAgent.py` needs `--name myagent`; the environment name may keep underscores and dashes.

`create` re-run uploads the latest code and rewrites the predictor; a running agent is left untouched (`start`, or `restart` from Python, rolls it onto the new code).
`hops agent query myagent --data '{"prompt": "hello"}'` sends one chat turn through the agent's chat contract: the one set with `--chat-contract`, or else the one its manifest or OpenAPI document publishes.
A body with `instances` or `inputs` goes to KServe `predict` instead, which is what the legacy `Predict` class contract expects.
From Python, a protocol agent is spoken to with `agent.chat()`; the UI chat panel works too.

A model loaded inside the agent (torch, an embedder) needs more than the default 1 GB of memory: pass `--memory` to `hops agent create`, or the pod is OOM-killed while it loads.

## Price the turns, or cost reads zero

An agent deployment reports a cost per turn, per trace and per evaluation run, computed from the tokens its spans record against the prices **on the deployment**. Those prices default to nothing, so an agent deployed without them reports `0.0` everywhere — and `0.0` is what a free model reports too. Nothing in the UI distinguishes "this cost nothing" from "nobody said what it costs"; the giveaway is `costed_trial_rate` of `0.0` on a run.

Set them when you deploy, from the model the agent actually uses:

```python
agents.deploy_agent(
    "my_agent.py", name="myagent",
    tracing={
        "enabled": True,
        "input_token_price_per_million_tokens": 3.0,
        "output_token_price_per_million_tokens": 15.0,
    },
)
```

Reading the model out of the agent before you pick the numbers, and the list prices the CLI knows: `hops skills info hops-agent-deployment references/pricing.md`.

Checking the price against the model a real trace shows, and where the cost shows on a trace, a run and a window: `hops skills info hops-agent-deployment references/pricing.md`.

A trace is not readable the instant the reply is: read it with `agent.trace(reply.trace_id, wait=10)`; why, in `hops skills info hops-agent-deployment references/chat-client.md`.

Every chat answers 500, or a start takes long or prints no logs: `hops skills info hops-agent-deployment references/troubleshooting.md`.

**Confirm before deleting.** `hops agent delete` tears down the served agent irreversibly; confirm the exact name with the user, and never tear down an agent you created as a side effect (temp or test ones included) unless they asked. From Python it is `agent.delete(force=True)`, or `agent.stop()` and then `agent.delete()` — a plain `delete()` on a running agent raises `ModelServingException: Deployment not stopped`.

## Deploy — SDK

```python
import hopsworks

project = hopsworks.login()
agents = project.get_agent_serving()

agent = agents.deploy_agent(
    entry="my_agent.py",                 # .py file or a dir with pyproject.toml
    name="myagent",
    requirements="requirements.txt",
    environment="myagent",
    framework="langgraph",               # same value as AgentApp(framework=...)
    chat_config="hopsworks",             # AgentApp speaks the Hopsworks agent protocol
    tracing={"enabled": True},           # spans for evals, feedback and failure analysis
    # memory: omitted, an agent with no stored policy gets every tier; False deploys without
)
agent.start(await_running=600)
# After editing the code: deploy_agent again, then agent.restart()
```

### Framework and chat contract

Every agent deployment carries both in its config, the same fields as the **Agent framework** and **Chat contract** of the UI's deployment form.
Always set them:

- **`framework`** is injected into the pod as `AGENT_FRAMEWORK`.
  It also picks the model provider of the agent's failure analysis (OpenAI for `openai_agents`, Anthropic for `claude_agents`), and keeps the Claude login token away from agents that are not built on the Claude SDK.
  A deployment without one shows as **Custom** in the UI.
- **`chat_config`** tells the chat panel and chat clients how to talk to the agent.
  Use `"hopsworks"` for an `AgentApp` agent, `"openai"` for an OpenAI-compatible server, or a dict such as `{"protocol": "simple", "path": "/chat", "message_field_in": "body", "message_field_name": "message"}` for a custom endpoint.
  Without one, the panel detects the contract from the running agent.

From a local script or package, `deploy_agent` reads both from the code when you omit them.
The framework comes from a string literal in `AgentApp(framework="...")`; a name the platform does not know is recorded as `custom`, and calls that name different frameworks record none.
A new agent that builds an `AgentApp` gets the `"hopsworks"` contract.
**A git-backed agent is not read, so pass both explicitly.**
On a redeploy that omits them, the framework is the code's literal when it has one and the stored value otherwise, and the chat contract is kept.
So a framework changed in the UI is replaced on the next bare redeploy when the code names a different one: change it in the code, or pass `framework=`.
Check with `hops agent info myagent` (the **Framework** and **Chat contract** rows) or `agent.deployment.predictor.agent_framework` / `.chat_config`.

A2A discovery (the agent's hostname, a public card, gRPC) and calling another agent with `remote_agent`: `hops skills info hops-agent-deployment references/a2a.md`.

`deploy_agent` here is model serving's call (`project.get_model_serving().deploy_agent(...)` takes the same arguments) returning an `Agent`. `agent.deployment` is the `hsml` deployment for resources, scaling and describe.

An agent scales like a model deployment: pass `scaling_configuration=PredictorScalingConfig(...)` to `deploy_agent` (instances, the metric and its target; `min_instances=0` rests at zero when idle and wakes on the first request, the SDK's default minimum being 1). The choices and their rules are in [hops-autoscaling](../../scaling/hops-autoscaling/SKILL.md).

### Let the deployed agent use Hopsworks skills

- `AgentApp` selects all packaged playbooks by default, whatever the framework. Pick `platform_skills="none"`, `"all"`, or a list of folder names from the installed package. Omit `hops-trino-sql` if the agent already has a SQL tool. The environment equivalent is `HOPSWORKS_AGENT_SKILLS=all|none|name1,name2`; code takes precedence. Keep `skills=` on `AgentApp` for the A2A Agent Card.
- Set `skills = agent_app.platform_skills`. For Claude, pass `ClaudeAgentOptions(**skills.claude_options(), allowed_tools=["Bash(hops *)"])`. Use Claude Agent SDK 0.1.62 or later and open a fresh client per handler invocation. Selected packaged skills are staged without tool grants. Project-owned skills and any tool grants they declare remain active for every platform selection. Scope Bash to the commands the agent should run with its deployment credential.
- For LangGraph, LlamaIndex, OpenAI Agents or custom handlers, the same selection applies but these frameworks have no skill loader. Add `skills.catalogue()` to the system prompt, register `skills.read_skill(name, path="SKILL.md")` as a tool for reading the playbook and relative references, and supply tools for the CLI operations that agent should perform.
- A serving pod supplies `REST_ENDPOINT`, the project identity and a credential mount (`SECRETS_DIR=/keys`). The internal SDK client tries `token.jwt` then `api.key`; deployments mount their own `api.key`. Check access with `hops job list` inside the agent container.

Source in a Git repository (cloned on each start, auto-redeploy on push): `hops skills info hops-agent-deployment references/git.md`.

## Talk to the agent — SDK

```python
agent = agents.get_agent("myagent")           # by name or deployment id; None if missing
agents.get_agents()                            # every agent in the project, for scripts

reply = agent.chat("hello")                    # ChatReply: .text, .conversation_id, .trace_id
agent.chat("and then?", conversation_id=reply.conversation_id)

stream = agent.chat_stream("tell me more")     # the protocol's SSE stream
for delta in stream:
    print(delta, end="")
stream.reply.trace_id; stream.tool_events      # after the stream is read

agent.give_feedback(reply.trace_id, "positive")
agent.url                                      # https://<gateway>/v1/<namespace>/<name>, for other clients
agent.manifest()                               # what the agent advertises
```

A turn that takes minutes (the client timeout) and a turn the application answers itself (no model call): `hops skills info hops-agent-deployment references/chat-client.md`.

Messages go through the cluster's inference gateway, the route the chat panel uses; the logged-in user's credential is accepted there. From outside Hopsworks, log in with an API key.

**A ready-made chat app for people outside Hopsworks**: `app = agent.create_chat_app()` (or `deploy_agent(..., chat_app=True)`, or "Create chat app" on the deployment page) creates and starts a Hopsworks app named `<agent>_chat` that speaks AG-UI to the agent: streaming, tool calls, attachments, the agent's questions, and thumbs up or down. Members open it with their Hopsworks login and chat as their Hopsworks user (the same subject, and memory, as the chat panel); turning on the app's public link shares it, and public visitors are anonymous with their own memory. The app sets the subject either way, and no serving key reaches the browser. Its thumbs up and down reach the Feedback tab marked "via chat app" (`Feedback.given_via == "chat-app"`). App variables change it: `CHAT_TITLE`, `CHAT_WELCOME`, `CHAT_SHOW_TOOL_CALLS`, `CHAT_ACCENT_COLOR`, `CHAT_LOGO_URL`, and `CHAT_THEME_DIR`, a project folder such as `Resources/chat-theme` with a `theme.css` and a `logo.svg`/`.png`. `agent.chat_app()` returns it, and it is deleted with the agent. To change more than the variables allow (its page, layout, components, routes of its own): `hops app chat-template <dir>`, edit it (read its `AGENTS.md` first, and keep the chat's identity and safety to the package as it says), then `hops app deploy <chat app> <dir>`, which restarts the app on that folder sealed with its hash; see **hops-agent-chat**.

`manifest()`'s shape, tool events by id and their two shapes, reading a conversation back, and a custom chat UI over `agent.url`: `hops skills info hops-agent-deployment references/chat-client.md`.

## Next Steps

- Evaluate, monitor and improve the deployed agent: **hops-agent-evals** (suites, online sampling, feedback, failure analysis).
- Scheduled/batch coding agent instead of a served one: **hops-agent-task**.
- Model-backed online predictor: **hops-online-inference**.
- Instances, scale metric, scale to zero when idle: [hops-autoscaling](../../scaling/hops-autoscaling/SKILL.md).
- Answering questions about metrics: `semantic_tools(framework, "<semantic project>")` in the tool list, see [hops-semantic](../../data/hops-semantic/references/agent-tools.md).
- Agent serving dependencies: [hops-environments](../../platform/hops-environments/SKILL.md) — clone `python-agent-pipeline` and install requirements.
- Give the agent feature-store access for RAG: **hops-fv** (online feature vectors). Pass entity IDs (e.g. `user_id`) in the query so the agent can look up application state from the feature store.
- Agent memory or app state in the project database (`MYSQL_*` variables, password secret, privileges, RonDB table rules): **hops-app-db**.
