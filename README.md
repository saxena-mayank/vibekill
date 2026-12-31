<p align="center"><img src="src/vibekill/report/icon.svg" width="64" height="64" alt=""></p>
<h1 align="center">vibekill</h1>

<p align="center"><strong>Kills the vibe before your diff kills production.</strong></p>

<p align="center">
  Local-first agentic code review, built for the way AI-generated code actually fails.<br>
  Four agents. One report. Public egress blocked in local mode.
</p>

<p align="center">
  <img alt="Python 3.13+" src="https://img.shields.io/badge/python-3.13+-blue">
  <img alt="Licence Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-green">
  <img alt="Runs offline" src="https://img.shields.io/badge/network-none%20required-black">
</p>

---
**[Quick start: review a pull request in five minutes](docs/QUICKSTART.md)**

## Try it

vibekill is not on PyPI yet, so install it from this repository. You need Python 3.13 or
newer and git:

```bash
git clone https://github.com/saxena-mayank/vibekill.git && cd vibekill
python3 -m venv .venv && source .venv/bin/activate   # python3 must be 3.13+
pip install -e ".[ui]"
vibekill ui                                          # then open http://127.0.0.1:8501
```

Paste a pull request link in the sidebar and select **Run review**. You need no model and
no account. If the PR changes more than its title says, the report shows which files
don't trace back to it, with a question to ask the author for each one. The
[quick start](docs/QUICKSTART.md) covers private repositories, adding a model and common
errors.
### Review a pull request from its link
```bash
export GITHUB_TOKEN=...      # private github.com repositories (GH_ENTERPRISE_TOKEN for a company server)
vibekill review --pr-url https://github.com/owner/repo/pull/12/files --format html
vibekill ui                  # or paste the same link into the web form
```
The title and description are read from the PR, so there is nothing else to pass. A link
on any other host is treated as GitHub Enterprise Server (`https://HOST/api/v3`). If your
server uses an internal certificate authority, vibekill trusts it when your operating system does;
otherwise point `SSL_CERT_FILE` at the CA file.
The token is read from `GITHUB_TOKEN` for github.com and `GH_ENTERPRISE_TOKEN` for any other
server, so a link never sends your token to a server it wasn't made for. It is never accepted as a
flag, so it stays out of your
shell history. vibekill only reads the PR, and never posts to it.
It downloads each changed file at the PR's head commit (one API call per file) so the
built-in checks, ruff, bandit and semgrep run on them, in a temporary folder that is
deleted afterwards. Files over 2,000,000 characters, binaries and deleted files are
skipped, and the report lists any it couldn't fetch. Config files from the PR
(`pyproject.toml`, `ruff.toml`, `setup.cfg` and similar) are not copied, so a PR can't
change how it is checked. Without the project's config, ruff runs a fixed set of
correctness rules (`E4,E7,E9,F`) and ignores any config file above the temporary folder.
## The problem

Vibe-coded PRs don't look like bad code. That's the problem.

They have clean names, docstrings, type hints, and a test file. They pass CI. They
read like something a careful engineer wrote on a good day. So they get approved in
forty seconds with a 👍, because there is nothing to *see*.

Then you find out:

- the input validation guards a path nothing reaches, and the actual sink is three
  lines lower, unguarded
- `assert result is not None` is the entire test, so it passes no matter what the
  function returns
- an exception is caught and dropped, so the failure surfaces two services away
  next Tuesday
- there is a `UserRepositoryFactory` with one implementation, and a `retry_call`
  helper that duplicates the `retry` already sitting in `utils/`
- the whole thing is 300 lines where 40 would do

None of that is a typo a linter catches. All of it is what a model produces when
you ask for a feature and it decides to be thorough.

**The volume is the part people underestimate.** Extra code isn't free — it gets
read, tested, debugged and migrated for as long as the project lives. A PR that is
five times larger than the problem it solves is a bill your team pays every
quarter, forever, and nobody ever sends the invoice.

## What vibekill does

```bash
vibekill review --base main
```

Four agents review the diff in parallel:

| Agent | What it hunts |
|---|---|
| 🔓 **Security** | injection, missing authorisation, secrets, crypto misuse, unsafe deserialisation |
| 🐛 **Code quality** | logic bugs, swallowed errors, resource leaks, broken contracts |
| 🧪 **Testing** | tests that would pass even if the code were wrong |
| ✂️ **Complexity** | code that is bigger or more abstract than the problem needs |

That fourth one is why this exists. Every review bot finds SQL injection. Almost
none will tell you that your factory has one implementation, or that you just
rewrote a helper that already exists two directories over.

### Works before you install a model

```
$ vibekill review --base main

Changes requested · 2 blocker, 3 major, 5 minor

app/users.py
  🛑 :3   Possible hardcoded credential
  🛑 :9   SQL query built by string interpolation
  ⚠️ :17  Exception silently swallowed
  •  :6   `find_user` ignores `locale`, `include_deleted`
  •  :21  `retry_call` ignores `backoff`, `jitter`, `logger`

tests/test_users.py
  •  :5   Weak assertion in `test_find_user` — only checks the result is not None
  •  :9   `test_placeholder` asserts a constant that is always true
```

No GPU, no model, no network. Deterministic analysers and built-in checks do that
much on their own. Add a local model and the agents layer judgement on top:
reachability, whether a test constrains anything, whether an abstraction is
earned.

## What changed and why
An AI tool can turn a one-endpoint request into 15 files, and the person approving it,
who may not read the language, has to work out which ones matter. vibekill compares what
the PR says it does with what it changes, and puts every changed file in one group:
| Group | Meaning |
|---|---|
| CORE | Needed for the stated change |
| SUPPORTING | Tests, config and wiring that go with it |
| INCIDENTAL | Formatting, renames, moved or generated files |
| UNTRACED | No visible link to the stated change |
Each file and each block of code gets a one-line explanation in plain language. In the
HTML report every block has an **Info** button that opens what changed, why it may be
there, and the question for the author. Files that don't trace back become questions, for
example "Why does this PR touch `utils/date.py`?". They are questions, not verdicts, and
they never change the exit code.
Tell it what the PR is for:
```bash
vibekill review --base main \
  --pr-title "Add GET /users endpoint" \
  --pr-body-file pr_body.md \
  --intent-file specs/users/tasks.md   # any markdown: a ticket, a spec, a task list
```
In CI, pass the title and body through environment variables as shown in the CI example.
You get `review.html`, a single Markdown comment body (`--format pr-comment`, written to
`review.comment.md`), and the same data in `review.json` under `comprehension`.
How it decides, with no model needed:
- Intent is matched to files by path, by named symbols, and by shared words.
- Signals are plain facts: formatting-only edits, pure renames, code moved between files, a
  Python file nothing else in the change uses, an abstraction with one implementation, a
  copied function body, and the size of the change.
- If you give it a model, the model only adds one sentence per file, and only when it
  quotes a line the change really added.
If the description doesn't say why each area changed, it asks for that too. Switch the
whole check off with `--no-scope`; settings are under `[scope]` in
[vibekill.example.toml](vibekill.example.toml).
## Local mode: nothing leaves your machine

Most tools say "we don't store your code." vibekill enforces it at the socket
layer, and you can check:

```
$ vibekill doctor

air-gap verification
  egress is blocked: a connection to example.com:443 was refused by the guard
  before any packet left the process
```

While a local review runs, every outbound connection to a non-allowlisted host raises.
DNS resolution too — a lookup is already traffic leaving the building. Child
analysers get a scrubbed environment with `GITHUB_TOKEN` and friends stripped out.
`semgrep --config auto` is refused, because it tells the Semgrep registry your
languages, frameworks and project URL.

In local mode your proprietary diff cannot reach a model vendor, because the socket won't
open. A team can choose to allow one hosted model, see
[Using a hosted model](#using-a-hosted-model-optional).

## Install

```bash
# Not on PyPI yet: install from a clone of this repository, inside a virtualenv.
pip install -e .               # the CLI and API
pip install -e ".[ui]"         # adds the Streamlit UI
# Or straight from GitHub, without cloning:
pip install "vibekill @ git+https://github.com/saxena-mayank/vibekill.git"
```

ruff (code errors), bandit (security) and semgrep come with vibekill and run on every
review. semgrep runs vibekill's own starter rules for Python and JavaScript/TypeScript,
which are local files and need no network. They are about 280 MB installed, so a full
install with the UI is roughly 1 GB on disk. Your own semgrep rules run in addition; see
`[tools]` in [vibekill.example.toml](vibekill.example.toml).

### Air-gapped install

The machine that runs reviews never needs network — but `pip install` does, so a
bare wheel is not enough. Download the offline bundle from this repository's
**Releases** page; it carries vibekill plus every dependency as wheels.

```bash
# after downloading the bundle on a connected machine, carry it across
mkdir vibekill-install
# VERSION is the release you downloaded
tar -xzf vibekill-VERSION-offline-py313-linux-x86_64.tar.gz -C vibekill-install
sh vibekill-install/install.sh ~/.local/vibekill
export PATH="$HOME/.local/vibekill/bin:$PATH"

vibekill doctor    # confirms egress is blocked
```

Nothing in that path touches PyPI — the installer runs `pip --no-index`.

| Bundle | Size | Contents |
|---|---|---|
| `vibekill-VERSION-offline-py313-linux-x86_64.tar.gz` | ~110 MB | CLI and API |
| `vibekill-VERSION-offline-full-py313-linux-x86_64.tar.gz` | ~220 MB | adds the Streamlit UI |
Sizes are measured downloads of every wheel for Python 3.14 on Linux x86_64 and change a
little with the version. About 70 MB of either bundle is semgrep. The difference between
the two is Streamlit's dependency tree: pandas, pyarrow and numpy. Take the smaller one
unless you need the UI on that machine.

Release bundles are built for Python 3.13 on Linux x86_64 because compiled
wheels are Python-ABI and platform-specific. For any other target, build on a
matching connected machine with `make bundle`; the generated filename records
its Python and platform tag.

### Docker

```bash
docker build -t vibekill:local .
mkdir -p reports
docker run --rm --network none \
  -v "$PWD:/repo:ro" -v "$PWD/reports:/reports" \
  vibekill:local review --repo /repo --base main --provider none --output /reports
```

`--network none` gives you a hard guarantee at the kernel level; the socket guard
inside the process is then the second layer.

## Quickstart

```bash
vibekill review                  # the last commit
vibekill review --base main      # a branch against main
vibekill review --uncommitted    # what you haven't committed yet
vibekill doctor                  # environment check + prove egress is blocked
```

`vk` works as a shorter alias for all of it. Reports land in `.vibekill/` as
`review.md`, `review.html` and `review.json`.

Working on a source checkout:

```bash
cd vibekill
make install     # venv + dev and UI extras
make demo        # review a repo seeded with deliberate slop
```

### Add a local model

```bash
ollama pull qwen2.5-coder:7b
vibekill review --model qwen2.5-coder:7b

# or any OpenAI-compatible server: llama.cpp, vLLM, LM Studio, TGI
vibekill review --provider openai --llm-url http://127.0.0.1:8080 --model local
```

### UI and API

```bash
vibekill ui       # Streamlit at http://127.0.0.1:8501: paste a PR link, get the report
vibekill serve    # FastAPI at http://127.0.0.1:8000, docs at /docs
```

```bash
curl -X POST http://127.0.0.1:8000/reviews \
  -H 'Content-Type: application/json' \
  -d '{"repo_path": "/path/to/repo", "base": "main", "provider": "none"}'
```

### API

The local API is synchronous and stateless: one request remains open until its
review finishes, and one review runs per process. Keep it on loopback unless an
authenticating proxy restricts both callers and repository paths. See
[docs/API.md](docs/API.md).

> ⚠️ **The API has no authentication** and accepts filesystem paths on the server.

### CI

```yaml
on: pull_request

permissions:
  contents: read
  security-events: write

jobs:
  vibekill:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0              # needed to compare against the base branch
      - run: pip install "vibekill @ git+https://github.com/saxena-mayank/vibekill.git"
      - name: Review
        run: vibekill review --base "origin/$BASE_REF" --format markdown,html,sarif,pr-comment
        env:
          BASE_REF: ${{ github.base_ref }}
          # The PR title and body are written by the author. Pass them through env,
          # never paste them into the script text.
          VIBEKILL_PR_TITLE: ${{ github.event.pull_request.title }}
          VIBEKILL_PR_BODY: ${{ github.event.pull_request.body }}
      - name: Show what changed and why
        if: always()
        run: cat .vibekill/review.comment.md >> "$GITHUB_STEP_SUMMARY"
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: vibekill-report
          path: .vibekill/
      - uses: github/codeql-action/upload-sarif@v3
        with:
          sarif_file: .vibekill/review.sarif
```

Exits non-zero when something at or above `fail_on` (default `blocker`) survives. The
"what changed and why" part is advisory and never changes the exit code. Open
`review.html` from the artifact to click through each block.

## Two modes, one engine

|  | Air-gapped (default) | GitHub-connected |
|---|---|---|
| Diff from | local git, `merge-base(base, head)` | GitHub PR API |
| Results to | `.vibekill/` + stdout | returned locally; fetch-only in v0.1 |
| Network | everything blocked but allowlisted hosts | GitHub API + configured model host only |

```bash
export GITHUB_TOKEN=...     # a github.com token; GH_ENTERPRISE_TOKEN for a company server
vibekill review --mode github --github-repo owner/name --pr 42
```

**GitHub mode is not "cloud mode."** The model still runs wherever you put it.
Self-hosted runners plus a local Qwen gives you PR analysis and SARIF annotations
while no code reaches a model vendor. Vibekill v0.1 is fetch-only and never posts
comments or review state back to GitHub.

## Why it isn't noisy

A review bot that cries wolf gets muted in two weeks, and a muted bot catches
nothing. Precision is chosen over recall everywhere:

**Every model finding must quote the line it cites.** The aggregator reads the real
line and compares. No match, it's dropped and counted. A 7B model *will*
confidently cite line 412 of an 80-line file — this makes that harmless instead of
embarrassing.

**No model blocks a merge on its own.** `blocker` requires a deterministic
analyser to agree, or a verified high-confidence security finding. Everything else
caps at `major`.

**Changed lines only.** Touching one line in a legacy file will not bury you in
pre-existing issues you didn't cause.

**Failures are visible.** "No findings" and "the security agent timed out" are
different facts, and the report says which.

Every review tells you what it threw away:

```
3 findings discarded as unverifiable, 7 merged as duplicates, 0 below the
confidence floor.
```

## How it works

```
  source adapter  ->  ReviewContext
                          |
                 deterministic analysis          ruff · bandit · semgrep
                 (parallel processes)            + built-in checks
                          |
                    Evidence Pack
                          |
        security · quality · testing · complexity      (LangGraph, concurrent)
                          |
       evidence gate -> dedup -> severity policy -> verdict
                          |
          markdown · HTML · JSON · SARIF
```

Analysers run **first**, and their output is the agents' input. The model's job is
triage and judgement — "semgrep flagged this sink; is it reachable given the check
three lines up?" — not detection from scratch. That is a far easier task for a
model small enough to run on your own hardware.

Full design in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

<p align="center">
  <img src="docs/architecture.svg" alt="Vibekill architecture: local Git or GitHub PR input, deterministic analysis, four parallel agents, evidence-gated aggregation, and UI/API/CLI/report outputs" width="100%">
</p>

## Documentation

- [Quick start](docs/QUICKSTART.md): review a pull request in a few minutes
- [Architecture](docs/ARCHITECTURE.md) — components, data flow, and design trade-offs
- [Local API](docs/API.md) — endpoints, security boundary, and examples
- [Troubleshooting](docs/TROUBLESHOOTING.md) — Git, models, analyzers, Docker, and offline bundles
- [Evaluation](eval/README.md): measure the scope check on your own PRs
- [Contributing](CONTRIBUTING.md) — add a check, agent, source, or analyzer
- [Security policy](SECURITY.md) — deployment guidance and private disclosure
- [Releasing](docs/RELEASING.md) — PyPI, wheels, and air-gapped bundles

## Configuration

`vibekill.toml` in your repo root, or `VIBEKILL_*` environment variables. Every
option is in [vibekill.example.toml](vibekill.example.toml).

```toml
fail_on = "blocker"

[llm]
provider = "auto"          # auto | ollama | openai | none
model = "qwen2.5-coder:7b"

[agents.complexity]
extra_instructions = "This codebase prefers explicit code over clever code."
```

### Who can change network policy

In CI the checked-out `vibekill.toml` belongs to the PR author, so it cannot widen
what vibekill may reach. For a commit-range review (`--base`), these keys are read
from the **base ref** only: `mode`, `enforce_airgap`, `allow_hosts`, `llm.base_url`,
`llm.api_key`, `github.api_url`, `github.token`. A PR that edits them is ignored and
the report says so. Everything else in the file (`fail_on`, agent settings, ...) still
comes from the PR.

To allow a host (for example a model your organisation has approved), set it on the
base branch or in the CI job's environment, e.g. `VIBEKILL_ALLOW_HOSTS`. Environment
variables and CLI flags are set by whoever runs the job, so they always apply.
`--uncommitted` reviews use your working-tree file. `--trust-head-config` does the
same for a commit range, for your own machine only.

## Using a hosted model (optional)
Local mode is the default and stays that way. If your organisation has approved a hosted
model, you can use it for better explanations and reviews.
| Provider | `llm.provider` | `llm.base_url` |
|---|---|---|
| OpenAI | `openai` | `https://api.openai.com/v1` |
| Azure OpenAI | `openai` | `https://YOUR-RESOURCE.openai.azure.com/openai/v1` |
| Gemini | `openai` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| Llama through your own gateway | `openai` | your gateway's OpenAI-compatible URL |
| Anthropic | `anthropic` | `https://api.anthropic.com` |
| Amazon Bedrock (Bedrock API key) | `bedrock` | `https://bedrock-runtime.REGION.amazonaws.com` |
Set it up in the CI job's environment, not in the PR:
```bash
VIBEKILL_LLM__PROVIDER=openai
VIBEKILL_LLM__BASE_URL=https://YOUR-RESOURCE.openai.azure.com/openai/v1
VIBEKILL_LLM__MODEL=your-deployment-name
VIBEKILL_LLM__API_KEY=...        # a CI secret, never a file in the repo
VIBEKILL_ALLOW_HOSTS='["127.0.0.1", "YOUR-RESOURCE.openai.azure.com"]'
```
- The provider, URL, key and allowed hosts are read from the base branch, from environment
  variables, or from a file named by `VIBEKILL_ADMIN_CONFIG`. A PR cannot change them, so a
  PR that edits `vibekill.toml` to turn this on is ignored and the report says so.
- A host that is not in `allow_hosts` is never contacted, and there is no fallback to a
  different one.
- Every report says what ran: `Model: local (qwen2.5-coder:7b), no data left this machine`
  or `Model: external (api.example.com, your-model), diff sent`.
- In this mode the diff leaves your network. The air-gap statements above are for local mode.
## What it won't do

Stated plainly, because a tool that oversells itself gets uninstalled:

- **Four agents, but not a 4× speedup.** They run concurrently; their model calls
  queue behind a semaphore of 2, because one local runtime doesn't go faster with
  four callers waiting on it.
- **The socket guard covers Python, not arbitrary subprocesses.** For a hard
  boundary run the container with `--network none`; the guard is the second layer.
- **Reinvention detection is shallow.** The complexity agent sees repo file paths,
  so it catches "there's already a `utils/retry.py`". No semantic similarity yet.
- **Duplicate detection is near-literal.** Copy-paste with renamed variables gets
  past the built-in check and relies on the agent.
- **Python is best supported.** AST-level checks are Python-only today. JavaScript and
  TypeScript get regex checks, the starter semgrep rules and the agents; other languages
  get regex checks plus the agents.
- **The scope check compares words and imports, not meaning.** If the PR says "customers"
  and the code says "clients", the file is called untraced. Treat UNTRACED as a question.
- **"No visible link" is not "unreachable".** Plugins and code wired up through config look
  isolated.
- **Structural checks are Python-only and look only at the files in the change.** The
  unused-file, one-implementation and copied-function checks cannot see the rest of the
  repository. Other languages are grouped by path and extension, and the report says so.
- **The evaluation set is small and written by this project.** Its high scores don't predict
  accuracy on your code. [eval/README.md](eval/README.md) shows how to measure it on your
  own PRs.
- **A model sentence is a suggestion.** It is kept only if it quotes a real added line,
  which proves the line exists, not that the sentence is right.
- **It doesn't post to GitHub.** The comment body is written to a file for you to post.
- **The semgrep rules are a small starter set.** There are 13, for Python and
  JavaScript/TypeScript only. Finding nothing is not a security clearance. Each rule is
  narrow because wide ones were wrong on real code (see `CONTRIBUTING.md`), so it misses
  variants it was not written for.
- **It is advisory.** A finding is a prompt to look, not a verdict. It will not
  catch every bug and will occasionally flag something you disagree with.

## Contributing

A new check is one function. A new agent is about forty lines. See
[CONTRIBUTING.md](CONTRIBUTING.md).

```bash
make test      # 500+ tests, about a minute
make lint
make demo      # review a repo seeded with deliberate slop
```

Good first issues are listed at the bottom of CONTRIBUTING. The most valuable ones are
labelled real pull requests for the evaluation in [eval/](eval/README.md), and a corpus for
the agent prompts, which are still tuned by hand.

## Licence

Apache-2.0. See [LICENSE](LICENSE).

---

<p align="center"><sub>
Ship the feature. Kill the vibe.
</sub></p>
