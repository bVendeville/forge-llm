"""
Local LLM backends - play with a model running on your own machine.

:class:`~python_wrapper.llm_agent.LLMAgent` only needs a
``complete(prompt) -> str`` function; this module provides ready-made ones for
the two common local setups:

- :func:`ollama_complete` — an `Ollama <https://ollama.com>`_ server
  (``ollama pull gemma3`` and go). Standard library only.
- :func:`transformers_complete` — HuggingFace ``transformers`` in-process
  (uses your GPUs via ``device_map="auto"``).

Example (local Gemma via Ollama, playing the GUI seat)::

    from python_wrapper.remote_client import RemoteForgeGame
    from python_wrapper.llm_agent import LLMAgent
    from python_wrapper.local_llm import ollama_complete

    complete = ollama_complete(model="gemma3:12b")
    game = RemoteForgeGame("http://127.0.0.1:8737", token="S3CRET")
    game.wait_until_ready(timeout=3600)
    game.play(LLMAgent(complete))

Practical notes for small local models:

- Keep the **constrained action space** (legal moves listed); the unconstrained
  one (moves hidden, proposed by id/name) is for strong models.
- Low temperature and small ``max tokens`` help grammar discipline; invalid
  replies are never fatal (the engine rejects with a reason and re-asks), but a
  model that *never* produces a valid ``ACTION:`` line will loop — cap games
  with ``play(agent, max_decisions=...)``.
- Long prompts: ``LLMAgent(complete, include_log=False, oracle=False)`` trims
  the prompt for small context windows.
"""

from typing import Callable, Optional

#: A short system preamble that markedly improves grammar discipline in
#: small local models.
SYSTEM_PROMPT = (
    "You are playing a game of Magic: The Gathering. Read the game state and "
    "the pending DECISION, then reply with EXACTLY ONE action line and nothing "
    "after it, in the grammar given at the end of the message (for example "
    "'ACTION: play 42' or 'ACTION: pass'). Prefer ids over names. Be brief: "
    "at most two short sentences of reasoning before the ACTION line."
)


def ollama_complete(model: str = "gemma3",
                    url: str = "http://localhost:11434",
                    temperature: float = 0.3,
                    num_predict: int = 200,
                    system: Optional[str] = SYSTEM_PROMPT,
                    timeout: float = 300.0) -> Callable[[str], str]:
    """
    A ``complete()`` backed by a local Ollama server (standard library only).

    Setup on the machine with the GPU::

        curl -fsSL https://ollama.com/install.sh | sh
        ollama pull gemma3          # or gemma3:12b, gemma3:27b, llama3.1, ...

    ``model`` is any tag from ``ollama list``.
    """
    import json
    import urllib.request

    def complete(prompt: str) -> str:
        body = {
            "model": model,
            "prompt": prompt,
            "system": system or "",
            "stream": False,
            "options": {"temperature": temperature, "num_predict": num_predict},
        }
        req = urllib.request.Request(
            url.rstrip("/") + "/api/generate",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode()).get("response", "")

    return complete


def openai_compat_complete(base_url: str = "http://localhost:8000/v1",
                           model: str = "",
                           api_key: Optional[str] = None,
                           temperature: float = 0.3,
                           max_tokens: int = 200,
                           system: Optional[str] = SYSTEM_PROMPT,
                           timeout: float = 300.0,
                           on_usage: Optional[Callable[[dict], None]] = None,
                           ) -> Callable[[str], str]:
    """
    A ``complete()`` for any **OpenAI-compatible** chat endpoint — which is how
    **vLLM** serves models, and also covers LM Studio, llama.cpp's server,
    TGI's compat mode, OpenRouter, etc. Standard library only.

    vLLM setup (use a SEPARATE venv — vLLM pins its own torch build)::

        python -m venv ~/vllm_venv && ~/vllm_venv/bin/pip install vllm
        ~/vllm_venv/bin/vllm serve google/gemma-2-9b-it \\
            --tensor-parallel-size 2        # split across two GPUs

    then::

        complete = openai_compat_complete(model="google/gemma-2-9b-it")

    ``model`` must match the served model name (vLLM: the model id you passed
    to ``vllm serve``; LM Studio/llama.cpp often accept anything). ``api_key``
    is optional for local servers. ``on_usage``, if given, is called with the
    response's ``usage`` dict (``prompt_tokens``, ``completion_tokens``, ...)
    after each request, e.g. to count tokens. The returned function holds no
    state, so one instance can serve many game threads at once.
    """
    import json
    import urllib.request

    def complete(prompt: str) -> str:
        messages = ([{"role": "system", "content": system}] if system else []) \
            + [{"role": "user", "content": prompt}]
        body = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        req = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
        if on_usage is not None:
            on_usage(data.get("usage") or {})
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "")

    return complete


def transformers_complete(model_id: str,
                          max_new_tokens: int = 200,
                          temperature: float = 0.3,
                          device_map: str = "auto",
                          system: Optional[str] = SYSTEM_PROMPT,
                          **model_kwargs) -> Callable[[str], str]:
    """
    A ``complete()`` backed by HuggingFace ``transformers``, loaded once and
    kept on the GPU(s).

    Examples::

        complete = transformers_complete("Qwen/Qwen2.5-1.5B-Instruct")
        complete = transformers_complete("google/gemma-2-9b-it")   # gated: accept
                                        # the licence on the Hub + `huggingface-cli login`

    Newer model families need a recent ``transformers``; upgrade with
    ``pip install -U transformers`` if loading fails with an unknown
    architecture error.
    """
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_id)
    model = AutoModelForCausalLM.from_pretrained(
        model_id, device_map=device_map,
        torch_dtype=model_kwargs.pop("torch_dtype", "auto"), **model_kwargs)
    model.eval()

    def complete(prompt: str) -> str:
        messages = ([{"role": "system", "content": system}] if system else []) \
            + [{"role": "user", "content": prompt}]
        inputs = tokenizer.apply_chat_template(
            messages, add_generation_prompt=True, return_tensors="pt"
        ).to(model.device)
        with torch.no_grad():
            out = model.generate(
                inputs,
                max_new_tokens=max_new_tokens,
                do_sample=temperature > 0,
                temperature=max(temperature, 1e-5),
                pad_token_id=tokenizer.eos_token_id)
        return tokenizer.decode(out[0][inputs.shape[1]:], skip_special_tokens=True)

    return complete
