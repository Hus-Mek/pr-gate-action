# pr-gate-action

A reusable GitHub Actions workflow that gates pull requests by risk. A deterministic classifier
puts every PR in a tier, the tier decides how much AI review the PR gets, and an optional fix
loop pushes a verified fix for blocking findings. Python 3.11+ standard library only.

## What it does

| Check | What it does |
|---|---|
| `attribution` | Fails when a pushed commit message carries an AI-tool attribution trailer. Runs on direct pushes to `main`/`master`; skipped (reports SKIPPED) on pull requests and on pushes that merge a PR. |
| `classify` | Classifies the merge commit against the base branch, labels the PR `risk:T0` to `risk:T3`, and posts or updates one summary comment. Then checks the PR's commits and body for AI-tool attribution. Fails on an empty diff (the branch is already merged), over the size cap, and when it finds attribution. |
| `review-pass` | T3 only: two independent review passes that write findings to a file instead of posting them. |
| `review` | T1 and T2: one review pass that posts inline findings. T3: posts only the findings both passes agree on. Fails while unresolved blocking findings remain on the head commit. To dismiss a wrong or stale finding, reply with why and resolve its thread, then re-run the failed `review` job: a re-run of the same commit reuses the posted review and only recounts. |
| `fix` | Same-repository PRs with blocking findings: an agent makes one `fix(review): ` commit with a regression test, and the gate verifies it. |
| `push-fix` | Pushes the verified fix commit to the PR branch, so the gate runs again. |

**Tiers.** A PR's tier is the highest tier any rule triggers:

- **T0**: docs and tests only. No AI review.
- **T1**: a small source change. One review pass.
- **T2**: over the T1 size limit (150 counted lines by default), a dependency manifest, or a
  hotspot file that repeated fix commits touched. One review pass with a stronger model.
- **T3**: a critical path such as `.github/`, auth, secrets, migrations or deploy files. Two
  independent passes and the agreement filter.

**What a review looks for.** Correctness bugs, security problems, and bad fixes or bad practice
measured against the repository's own code. Before judging, the reviewer reads each changed file
in full, finds the callers of changed functions, and looks for an existing helper and a
neighbouring file that solves the same kind of problem. A fix that leaves the bug reachable is
blocking. Duplicated helpers and code that departs from its neighbours are non-blocking and cite
the existing code. Style, naming and anything a linter catches are left out.

**Size cap.** Lines added plus deleted in non-trivial files count toward size. Lockfiles,
minified assets, snapshots, source maps and files marked `linguist-generated` in the base branch's
`.gitattributes` do not. Above the hard cap (400 by default) `classify` fails, unless the PR has
the `size-exception` label. The label is read live, so add it and re-run the job.

**Shortcuts.** `classify` reads the comments a PR adds and lists two kinds in the summary comment:
a temporary fix ("for now", "workaround", `TODO`) without an issue link, and a silenced check
(`noqa`, `type: ignore`, `eslint-disable`, `@ts-ignore`) without a reason. Comments that explain a
constraint are left alone. Set `shortcut_check: fail` to fail `classify` too; the default is `warn`.

**Agreement filter.** For T3, a finding is posted only when both passes report it on the same
file within three lines. A finding is blocking if either pass marked it blocking. Findings that
fall outside the diff are listed in the summary comment instead.

**Fix loop.** The `fix` job runs at most three rounds per PR, counted by `fix(review): ` commit
subjects. It only reads blocking findings posted by `github-actions[bot]`, so text other people
comment never reaches the agent. It refuses, comments, and hands the PR to a human when the agent
fails, makes other than exactly one commit, uses the wrong subject or author, edits anything under
`.github/`, adds no regression test, removes an existing assertion, or adds attribution. The job
that runs the agent never sees the push token: a separate `push-fix` job pushes the verified commit
from a bundle, with git hooks disabled and fast-forward only.

**Gate code is never the PR's code.** Every job checks out the gate scripts from this repository
at `gate_ref`. A PR cannot change the classifier, the policy or the fix-loop rules that judge it.

## Use it

Add `.github/workflows/pr-gate.yml` to the repository you want to gate (also in
[`examples/caller.yml`](examples/caller.yml)):

```yaml
name: pr-gate
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
  push:
    branches: [main, master]
permissions:
  contents: read
  pull-requests: write
  issues: write
  id-token: write
concurrency:
  group: pr-gate-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true
jobs:
  gate:
    uses: Hus-Mek/pr-gate-action/.github/workflows/gate.yml@v1
    with:
      gate_ref: v1
      review_provider: google # optional; google (Antigravity CLI), claude, or openrouter
    secrets:
      ANTIGRAVITY_OAUTH_TOKEN: ${{ secrets.ANTIGRAVITY_OAUTH_TOKEN }} # needed when review_provider is google
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }} # optional; needed when review_provider is openrouter
      PR_GATE_PUSH_TOKEN: ${{ secrets.PR_GATE_PUSH_TOKEN }}
```

- Keep `gate_ref` equal to the ref in `uses:`. The workflow file comes from `uses:`, and the
  scripts it runs come from `gate_ref`.
- The `permissions` block is required. A called workflow's jobs cannot get more than the caller
  grants, and the gate's jobs ask for `pull-requests: write`, `issues: write` and
  `id-token: write`.
- The workflow defines no concurrency group of its own; the caller's group cancels stale runs.
- Pass the secrets by name, not with `secrets: inherit`. GitHub only inherits secrets into a
  reusable workflow in the same organization or enterprise, so a caller in another owner gets
  empty secrets: the AI review and fix loop skip, and the `review` check still passes.

### Check names for branch protection

Checks appear as `<caller job id> / <gate job id>`, for example `gate / classify` and
`gate / review`. A merge guard that matches on the last ` / ` segment sees the same names as a
non-reusable install: `attribution`, `classify`, `review-pass`, `review`, `fix`, `push-fix`.

Require `classify`, not `attribution`, to block PRs that carry AI-tool attribution. On pull requests
the attribution check runs inside `classify`, and GitHub treats a skipped required check (such as
`attribution` on a PR) as passing. `review` is skipped when `classify` fails, so a protection rule
or guard should require `classify` to succeed, not only `review`.

### Secrets

All secrets are optional. Without them the gate still runs `attribution` and `classify`, and
skips the steps that need them.

| Secret | Used by | What it is |
|---|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | `review-pass`, `review`, `fix` | OAuth token for the Claude review and fix agent, and for the Claude Code fallback of `review_provider: google`. Without it, no Claude AI review runs and there is no fallback. |
| `ANTIGRAVITY_OAUTH_TOKEN` | `review-pass`, `review`, `fix` | Antigravity CLI credential JSON for `review_provider: google`. Without it, the Google review and review-fix loop are skipped with a notice (a skipped review never counts as a pass). |
| `OPENROUTER_API_KEY` | `review-pass`, `review`, `fix` | OpenRouter API key for `review_provider: openrouter`. Without it, the OpenRouter review and review-fix loop are skipped with a notice (a skipped review never counts as a pass). |
| `PR_GATE_PUSH_TOKEN` | `push-fix` | A classic personal access token with only the `repo` scope. Pushes made with the workflow's own `GITHUB_TOKEN` do not trigger new workflow runs, so the fix would never be re-reviewed. Without it, the fix loop is skipped. |

Pull requests from forks do not receive secrets, so they get `attribution` and `classify` only.

### Review provider

`review_provider` defaults to `google`, which runs the same review prompts through Antigravity CLI
(`agy`) on model `gemini-4-neon-high` by default (`antigravity_model` is passed to `agy --model`,
for example `antigravity_model: claude-opus-5-5-high`) with the Google AI Pro subscription
credential in `ANTIGRAVITY_OAUTH_TOKEN`. When that model fails, for example on a spent quota, the review
tries `antigravity_fallback_model` (default `claude-opus-5-5-high`, empty turns it off), then Claude
Code with `CLAUDE_CODE_OAUTH_TOKEN`. The fix agent follows the same order, but moves on only when a
model's quota is spent and it left the working tree and `HEAD` unchanged; Claude Code then uses the
model of the `claude` provider's fix step (Sonnet for T1, else Opus). Without the token, or when
quota stops the agent midway, the refusal comment says the model quota is spent. Set `review_provider: openrouter` to run on Claude Code CLI
(`@anthropic-ai/claude-code@2.1.347`) with `google/gemini-4-neon` and `OPENROUTER_API_KEY`,
or `review_provider: claude` to use Claude Code with `CLAUDE_CODE_OAUTH_TOKEN`. A calling repo
changes only its `with:` and `secrets:` blocks:

```yaml
    with:
      gate_ref: v1
      review_provider: google
    secrets:
      ANTIGRAVITY_OAUTH_TOKEN: ${{ secrets.ANTIGRAVITY_OAUTH_TOKEN }}
```

T1/T2 still post inline findings and one summary comment; T3 still runs two passes and posts only
what they agree on. The Antigravity review and fix agent run with a temporary home and repository
agent instructions (`CLAUDE.md`, `AGENTS.md`, `.claude`, `.mcp.json`) removed before they run.
The review gets read-only permissions (no write, command or network tools); the fix agent gets
workspace writes, read-only file discovery (`ls`, `find`, `rg`, `grep`, `cat`), git, the repo's
test/lint commands, and explicit command rules that deny reading the credential file or
environment (the token is unset before the CLI runs). Only the review and fix agent steps receive
`ANTIGRAVITY_OAUTH_TOKEN` (never a GitHub token). A missing token skips the review with a notice;
a crash or an empty or unreadable answer fails the job. With blocking findings on the head
commit, the `fix` job runs the same fix prompt through the selected provider; `push-fix` pushes
the verified commit and the gate re-runs.

### Per-repository policy

To change tier rules, size limits or path patterns, commit a copy of
[`gate/risk-policy.toml`](gate/risk-policy.toml) to `.github/pr-gate/risk-policy.toml` in your
repository. The gate reads it from the **base branch**, so a PR that edits the policy is judged by
the policy it is changing from. Without that file, the default policy in this repository is used.

## Develop

```sh
python -m unittest discover -s tests -t .
ruff check .
actionlint .github/workflows/gate.yml .github/workflows/test.yml examples/caller.yml
```

| Path | Purpose |
|---|---|
| `gate/classify.py` | Risk classifier: `git diff --numstat` in, tier, reasons and size out. |
| `gate/risk-policy.toml` | Default risk policy. |
| `gate/check_attribution.py` | Attribution check for a commit range and the PR body. |
| `gate/check_shortcuts.py` | Finds temporary fixes and silenced checks in added comments. |
| `gate/agree.py` | Agreement filter for the two T3 passes. |
| `gate/findings_from_answer.py` | Reads the OpenRouter review answer into `findings.json`. |
| `tools/review_loop.py` | Fix-round counting, fix verification, and a local `status` command. |
| `.github/workflows/gate.yml` | The reusable workflow. |
