# AI backends

The editor, simulation and local lint checks work without an AI backend.
The [configuration template](../config.example.yaml) selects Ollama.
Change **Settings → AI** or edit the existing `ai` section of `config.yaml`
with the app closed. First start creates that file. Updating the template
leaves existing settings unchanged.

## Before connecting

- **Offline Mode** (`ai.offline: true`) disables the app's review and
  generation requests. **Test connection** and [evals with `--run`](evals.md)
  can still contact a backend.
- Store API keys in the environment of the process that launches the app.
  Put only the environment variable's **name** in `api_key_env`. Check the
  configured server address before testing a connection.
- **Test connection** checks the selected model through the backend's
  metadata endpoint. It does not generate an answer or verify remaining
  credits. A public model list may work even with an invalid key.

## Choose a backend

The examples below show only the relevant settings. Merge them into the
existing configuration. Keep a model identifier offered by your server
or account. The template's examples may differ from your installation.

### Ollama (`ollama`)

Start the Ollama service and use the exact model name from `ollama list`.
The native client sends requests to the full chat URL. The connection
test reads `/api/tags` from the same host.

```yaml
ai:
  mode: ollama
  ollama:
    base_url: http://127.0.0.1:11434/api/chat
    model: "your-installed-model"
    num_ctx: 8192
    timeout_s: 300
```

Set `num_ctx` large enough for the program, tool table, references and
reply. Remove the template's `think` option if your model rejects it.
For a networked Ollama server, review what may leave the workstation.

### Claude (`claude`)

Set `ANTHROPIC_API_KEY` before starting Vibe CNC. The client uses the
Anthropic SDK installed from [requirements.txt](../requirements.txt).

```yaml
ai:
  mode: claude
  anthropic:
    model: "your-claude-model"
    api_key_env: ANTHROPIC_API_KEY
    max_output_tokens: 16000
    timeout_s: 180
```

Choose a model available to the API account. If it rejects `effort`,
clear that setting. The connection test looks up the model. A successful
lookup can still be followed by a billing or generation error.

### OpenAI-compatible servers (`openai`)

Use the API root. The client appends `/models` for connection tests and
`/chat/completions` for requests. This mode also supports compatible local
servers. With an empty model field, **Test connection** can list model IDs
returned by the server. Enter one before using the assistant.

```yaml
ai:
  mode: openai
  openai:
    base_url: https://api.openai.com/v1
    model: ""
    api_key_env: OPENAI_API_KEY
    timeout_s: 180
```

- For OpenRouter use `https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY`
  and the full model ID. Requests may reach a provider behind the router.
- For a server requiring no key, use a dedicated unset variable name such
  as `LOCAL_LLM_API_KEY`. A blank field falls back to `OPENAI_API_KEY`.
  If that variable holds a value, the client sends it to the configured host.
- Only set `max_output_tokens` and `reasoning_effort` if supported.
  The client sends the former as `max_completion_tokens`.

## What the backend receives

**AI ANALYZE** sends the selected code or a limited prefix of the program,
[shop policies](../policies.md), the tool table and control reference.
Local lint still checks the entire editor. The assist-box text stays in
place. The review instructions come from `ai.system_prompt`.

**AI GENERATE** sends the request and control reference. Corrections include
previous answers and lint feedback in the same conversation. Set
`ai.generate_prompt` to customize the generation instructions. The
[verifier](../vibe_cnc/verifier.py) checks returned code locally. Nothing
is applied to the editor automatically.

The [selected controller](../README.md#selecting-a-controller) supplies the
generation default, formatting examples and correction checks. Configured
prompts and [shop policies](../policies.md) stay in place across profile
changes. Review them when switching controls.

For FANUC, a correction that loses a tool word (including the offset),
removes an unsupported mode such as `G20`, or reduces the number of literal
calls such as `G65 P9010` is rejected. An incomplete simulation is a blocking
lint error even for a snippet, but the model is not asked to correct it:
once nothing else is left, the loop ends and the operation is yours to check. The
deletion check compares the draft with each correction. It cannot detect a call
missing from the original draft, evaluate macro variables or verify argument
values. Check generated code manually before machine use.
