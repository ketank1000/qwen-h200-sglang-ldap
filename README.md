# Qwen3.8-Flash on one H200, with LDAP login

Runs a 4-bit Qwen3.8-Flash-Next model with [SGLang](https://github.com/sgl-project/sglang) on **one** NVIDIA H200 in a Kubernetes cluster. People log in to a small web page with their company LDAP account and get their own API key. [LiteLLM](https://github.com/BerriAI/litellm) checks the keys and applies limits.

![Login page](docs/login.png)

```
Your users --1. log in--> Key page --> Company LDAP
     |                       | creates the key
     +-----2. use key----> LiteLLM --> SGLang on one H200
```

## Status

| Part | Tested |
|---|---|
| Key page (`portal.py`) | Yes, in a browser with a real OpenLDAP server and a stand-in for LiteLLM |
| Installer (`setup.sh`) | Dry run only |
| Kubernetes files | Format check only |
| The 4-bit model on SGLang and an H200 | **Not yet** |

## You need

- A Kubernetes node with a free H200, 128 GB of RAM or more, 200 GB of free disk and NVIDIA driver 580 or newer
- `kubectl` with admin rights, `envsubst` and `openssl`
- An LDAP group for allowed people and a read-only LDAP account
- Three files in this folder: `ca.crt` (LDAP server CA), `tls.crt` and `tls.key` (HTTPS)

## Install

```bash
git clone https://github.com/ketank1000/qwen-h200-sglang-ldap.git
cd qwen-h200-sglang-ldap
nano settings.env      # node, web address, LDAP and limits
./setup.sh
```

`setup.sh` tests LDAP before it starts the model. If it stops, it says why, and you can run it again.

The full guide, with daily tasks and fixes for common problems, is in [docs/setup-guide.pdf](docs/setup-guide.pdf). It mentions a zip file. If you cloned this repo, you already have the same files.

## Admin page

The LiteLLM admin page is not on the public address. Only people with `kubectl` access can open it. The first command prints the password. Keep the second one running, then open `http://localhost:4000/ui` and log in as `admin`:

```bash
kubectl -n llm get secret llm-secrets -o jsonpath='{.data.LITELLM_MASTER_KEY}' | base64 -d; echo
kubectl -n llm port-forward svc/litellm 4000:4000
```

This password controls everything, so do not share it.

## Usage reports

Save requests and tokens per person for one month as a CSV file:

```bash
./usage-report.sh 2026-12
```

The admin page shows the same under **Usage**. Cost shows as $0 because no price is set, so use tokens and requests. Prompts and answers are not saved by default.

## Files

| File | What it does |
|---|---|
| `settings.env` | The only file you need to edit |
| `setup.sh` | Installs everything |
| `portal.py` | Key page, and removal of people who left the LDAP group |
| `usage-report.sh` | Monthly usage per person as a CSV file |
| `k8s/` | Kubernetes files |

## Keep private things private

Certificates and keys are in `.gitignore`. `settings.env` is not, because it is part of the repo. After you fill in your real server names, do not push it to a public repo. This command makes git ignore your local changes:

```bash
git update-index --skip-worktree settings.env
```

## Model licence

The model weights are not in this repo and have their own [licence](https://huggingface.co/Qwen/Qwen3.8-Flash-Next/blob/main/LICENSE). Internal use is free. Giving outside people API access needs a separate licence from Qwen.
