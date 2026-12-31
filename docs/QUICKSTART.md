# Quick start

Review a pull request in a few minutes. No model, account or configuration needed.

## 1. Install

You need Python 3.13 or newer (`python3 --version`) and git.

```bash
git clone https://github.com/saxena-mayank/vibekill.git
cd vibekill
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[ui]"
```

The install downloads about 220 MB (most of it semgrep and the UI's libraries) and uses
about 1 GB on disk, so allow a few minutes.

If `python3` is older than 3.13, install a newer one and use it by name. On Amazon Linux or
Fedora: `sudo dnf install python3.13`, then `python3.13 -m venv .venv`. vibekill is not on
PyPI yet, so `pip install vibekill` and `pipx install vibekill` won't work.

## 2. Open the app

```bash
vibekill ui
```

Open <http://127.0.0.1:8501> in your browser. Running it on a remote server? Forward the
port from your own machine first: `ssh -L 8501:127.0.0.1:8501 you@server`.

In the sidebar:

1. Choose **Pull request link** and paste a link, for example
   `https://github.com/OWNER/REPO/pull/12`. Any public GitHub PR works.
2. Leave the model on **Deterministic checks only**.
3. Select **Run review**.

The **Review** tab shows the automatic checks, then the AI review, then the overall
verdict. **What changed and why** groups the changed files by purpose; select **Info** on
any block to see what changed and why it may be there.

## Prefer the command line?

```bash
vibekill review --pr-url https://github.com/OWNER/REPO/pull/12 --format html
```

Then open `.vibekill/review.html`. To review a branch in a repository on your machine:

```bash
cd /path/to/your/repo
vibekill review --base main --pr-title "What this change is for" --format html
```

## Private repositories

A token only works on the server that made it, so each server has its own variable.
`read -s` keeps the token out of your shell history:

```bash
read -rs GITHUB_TOKEN && export GITHUB_TOKEN               # a token made on github.com
read -rs GH_ENTERPRISE_TOKEN && export GH_ENTERPRISE_TOKEN # a token made on your company's GitHub server
```

vibekill sends each one only to its own server, so a link to another server never receives
your token. The token needs **Contents: Read** and **Pull requests: Read**; a fine-grained
token also needs the repository selected. If your organisation uses single sign-on, authorise
the token for it (Configure SSO on the token's page). You can also paste a token into the app
instead.

An expired or revoked token makes every request fail, public repositories included. If a
review says the token was rejected, make a new one or `unset` the variable.

A token also matters for public repositories: GitHub allows only 60 requests an hour
without one, and each review uses one request per changed file. Past that, files can't be
downloaded and the report says so.

For GitHub Enterprise, paste your server's PR link as usual. vibekill trusts the same
certificates as your operating system, so a company certificate authority that is
installed there needs nothing more. If you see `CERTIFICATE_VERIFY_FAILED`, the CA isn't
installed on this machine: ask your administrator for its `.pem` file and start vibekill
with `SSL_CERT_FILE=/path/to/ca.pem`.

## Add an AI model (optional)

The automatic checks run without one. To add AI review with a hosted model, for example
Azure OpenAI, pick it in the app's sidebar, or set these before starting:

```bash
export VIBEKILL_LLM__PROVIDER=openai
export VIBEKILL_LLM__BASE_URL=https://YOUR-RESOURCE.openai.azure.com/openai/v1
export VIBEKILL_LLM__MODEL=your-deployment-name
read -rs VIBEKILL_LLM__API_KEY && export VIBEKILL_LLM__API_KEY
export VIBEKILL_ALLOW_HOSTS='["127.0.0.1", "YOUR-RESOURCE.openai.azure.com"]'
```

The diff is then sent to that host, and every report says so. Other providers are in the
README under [Using a hosted model](../README.md#using-a-hosted-model-optional).

## If something goes wrong

| You see | Do this |
|---|---|
| `requires a different Python` while installing | Make the virtualenv with Python 3.13 or newer. |
| `Could not read the diff ... 404` | Check the link. For a private repository, set `GITHUB_TOKEN` (github.com) or `GH_ENTERPRISE_TOKEN` (company server). |
| `Could not read the diff ... 401 ... Bad credentials` | The token has expired, been revoked, or was made on a different server. Make a new one, or `unset` it for public repositories. |
| `CERTIFICATE_VERIFY_FAILED` | This machine doesn't trust your server's certificate authority. Start vibekill with `SSL_CERT_FILE=/path/to/company-ca.pem`. |
| `No model answered at ...` | Start the model, or choose **Deterministic checks only**. |
| `Port 8501 is already in use` | Run `vibekill ui --port 8502` and open that port. |
| `vibekill: command not found` | Activate the virtualenv again: `source .venv/bin/activate`. |
