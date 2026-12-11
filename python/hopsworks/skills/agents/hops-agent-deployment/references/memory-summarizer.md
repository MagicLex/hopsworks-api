# Memory: the summarizer, and a framework that keeps its own history

The tiers and the handler's reads are in SKILL.md, "Every agent has memory".

**Name the summarizer when the agent's model is not the provider's public API.**
The default folds with the provider the code uses (`openai_agents` and `claude_agents` their own, otherwise the single one of OpenAI and Anthropic the source imports), with none for a harness in a kept session (`ctx.claude_session()`), which carries the conversation itself, and with none when the code points its client at an endpoint of its own (`base_url`, Azure, Bedrock, Vertex) or comes from git: a summary carries the conversation, and must go where the agent's own calls go.
Then pass it, for example `memory=DeploymentMemoryConfig(summarize={"provider": "openai", "base_url": "http://vllm:8000/v1", "model": "llama-3.1-8b"})` or `{"provider": "hopsworks", "deployment": "my-llm"}` for an LLM served in the project, or `{"provider": "gateway"}` for an agent that answers with its model of the project's LLM gateway (`deploy_agent(llm=...)`): the summary then goes to that same model on the pod's own key.

**A framework that keeps its own history** (a LangGraph checkpointer, a LlamaIndex chat store) keeps it in the process, and a restart or a scale to zero loses it.
Read the conversation from `ctx.history` instead, and do not also give the framework a thread id it has history for, or the model reads every turn twice.
