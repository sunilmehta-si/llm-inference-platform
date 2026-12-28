"""The chat page's script, run by Node on a page of plain objects."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "gateway/static/app.js"
PAGE = """
const elements = {}, sent = [];
function element() {
  const on = {};
  return {on, value: "", textContent: "", classList: {toggle() {}, remove() {}}, append() {},
    remove() {}, focus() {}, addEventListener(name, run) { on[name] = run; }};
}
function range(min, max) {  // as a browser does: the value stays in the range, and min wins
  let value = max;
  return Object.assign(Object.defineProperty(element(), "value", {
    get() { return String(Math.max(this.min, Math.min(this.max, value))); },
    set(given) { value = Number(given); },
  }), {min, max});
}
const page = {"max-tokens": range(32, 512), "api-key": {...element(), value: "key"}};
globalThis.document = {
  getElementById: (id) => elements[id] ??= page[id] ?? element(),
  createElement: element, querySelectorAll: () => [],
};
globalThis.setInterval = () => {};
const get = (id) => document.getElementById(id);
const answers = {
  "/ui/config": () => Response.json({model: "m", max_output_tokens: LIMIT}),
  "/readyz": () => new Response(), "/v1/models": () => new Response(),
  "/v1/chat/completions": () => new Response(STREAM),
};
globalThis.fetch = async (path, options = {}) => {
  options.signal?.throwIfAborted();
  if (options.body) sent.push(JSON.parse(options.body));
  return answers[path]();
};
async function ask(prompt) {
  get("prompt").value = prompt;
  await get("chat-form").on.submit({preventDefault() {}});
}
const settled = () => new Promise((resolve) => setTimeout(resolve, 5));
"""


def run(steps, stream="", limit=512):
    """What `steps` pass to console.log as JSON, after the page has loaded."""
    if not shutil.which("node"):
        pytest.skip("needs Node")
    values = f"const STREAM = {json.dumps(stream)}, LIMIT = {limit};\n"
    script = f"(async () => {{ await settled(); {steps} }})();"
    code = values + PAGE + SCRIPT.read_text() + script
    done = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def delta(**fields):
    return f"data: {json.dumps({'choices': [{'delta': fields}]})}\n\n"


DONE = "data: [DONE]\n\n"
ERROR = 'console.log(JSON.stringify([get("error").textContent, get("request-stats").textContent]));'


@pytest.mark.parametrize("field", ["content", "reasoning", "reasoning_content"])
def test_an_answer_is_shown_whichever_field_it_comes_in(field):
    error, stats = run(f'await ask("hello"); {ERROR}', delta(**{field: "Hm"}) + DONE)
    assert error == "" and stats.startswith("First token")


@pytest.mark.parametrize("limit, asked", [(16, 16), (512, 128)])
def test_the_page_never_asks_for_more_tokens_than_the_gateway_gives(limit, asked):
    # The slider began at 32: under a MAX_OUTPUT_TOKENS of 16 every question was refused.
    steps = 'await ask("hello"); console.log(JSON.stringify(sent.map((body) => body.max_tokens)));'
    assert run(steps, delta(content="Hi") + DONE, limit) == [asked]


def test_stop_pressed_while_the_key_is_checked_sends_nothing():
    steps = f"""
      const check = answers["/v1/models"];
      answers["/v1/models"] = () => {{ get("stop").on.click(); return check(); }};
      await ask("hello");
      if (sent.length) throw new Error("sent all the same");
      {ERROR}
    """
    error, stats = run(steps, delta(content="Hi") + DONE)
    assert stats == "Stopped" and error.startswith("Generation stopped")
