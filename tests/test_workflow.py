import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/gate.yml"
CALLER = ROOT / "examples/caller.yml"
PAT = "secrets.PR_GATE_PUSH_TOKEN"
AGENT = "anthropics/claude-code-action@"
GATE_CHECKOUT = "repository: Hus-Mek/pr-gate-action"
# A local merge guard matches check names by their last " / " segment, so these ids are an API.
JOB_IDS = ("attribution", "classify", "review-pass", "review", "fix", "push-fix")
PERMISSION_RANK = {"none": 0, "read": 1, "write": 2}


def jobs(text):
    """Job name -> its body, from the two-space-indented keys under `jobs:`."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def header(text):
    """Everything before the top-level `jobs:` key."""
    return text.split("\njobs:\n", 1)[0]


def steps(block):
    """Step texts of a job body."""
    return re.split(r"^      - ", block, flags=re.MULTILINE)[1:]


def permissions(block, indent):
    """{scope: level} from a `permissions:` mapping at the given indent, or {} if there is none."""
    match = re.search(rf"^{indent}permissions:\n((?:{indent}  [\w-]+: \w+\n)+)", block, flags=re.MULTILINE)
    if not match:
        return {}
    return dict(line.strip().split(": ") for line in match.group(1).splitlines())


class PushTokenIsolationTest(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs(WORKFLOW.read_text(encoding="utf-8"))

    def test_push_runs_in_a_job_without_the_fix_agent_and_without_hooks(self):
        # The agent and the repo's tests can plant .git/hooks/pre-push or leave a process behind;
        # either would see the PAT if the push ran in the same job.
        pushers = {name: body for name, body in self.jobs.items() if 'push "$GITHUB_SERVER_URL' in body}

        self.assertTrue(pushers)
        for name, body in pushers.items():
            self.assertNotIn(AGENT, body, name)
            self.assertNotIn("pytest", body, name)
            self.assertIn("core.hooksPath=/dev/null", body, name)

    def test_agent_jobs_use_the_pat_only_before_the_agent_runs(self):
        for name, body in self.jobs.items():
            if AGENT in body and PAT in body:
                self.assertLess(body.rindex(PAT), body.index(AGENT), name)


class ReusableWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)

    def test_is_called_only_through_workflow_call(self):
        trigger = header(self.text).split("\non:\n", 1)[1]

        self.assertRegex(trigger, r"^  workflow_call:\n")
        self.assertNotRegex(trigger, r"(?m)^  (pull_request|push|pull_request_target):")

    def test_declares_gate_ref_and_optional_secrets(self):
        call = header(self.text)

        self.assertRegex(call, r"gate_ref:\n(?:        .*\n)*        default: v1\n")
        for secret in (
            "CLAUDE_CODE_OAUTH_TOKEN",
            "ANTIGRAVITY_OAUTH_TOKEN",
            "OPENROUTER_API_KEY",
            "PR_GATE_PUSH_TOKEN",
        ):
            self.assertRegex(call, rf"{secret}:\n(?:        .*\n)*        required: false\n", secret)

    def test_defines_no_top_level_concurrency(self):
        # The caller owns concurrency; a second group here would collide with it.
        self.assertNotRegex(header(self.text), r"(?m)^concurrency:")

    def test_keeps_the_job_ids_a_merge_guard_matches(self):
        self.assertEqual(tuple(self.jobs), JOB_IDS)

    def test_gate_scripts_come_only_from_pr_gate_action(self):
        # The PR's own .github/pr-gate files must never supply gate code.
        self.assertNotIn(".github/pr-gate/$f", self.text)
        self.assertNotIn("cp \".github/pr-gate", self.text)
        for name, body in self.jobs.items():
            if "$RUNNER_TEMP/gate/" in body:
                self.assertIn(GATE_CHECKOUT, body, name)
                self.assertIn("ref: ${{ inputs.gate_ref }}", body, name)
                self.assertIn('rm -rf "$src"', body, name)

    def test_gate_checkout_happens_after_the_callers_checkout(self):
        # A later checkout at the workspace root would wipe the nested gate checkout.
        for name, body in self.jobs.items():
            if GATE_CHECKOUT in body:
                self.assertLess(body.index("uses: actions/checkout@"), body.index(GATE_CHECKOUT), name)

    def test_policy_comes_from_the_base_branch_or_the_default_never_the_pr(self):
        for name, body in self.jobs.items():
            if GATE_CHECKOUT not in body:
                continue
            self.assertIn('git show "$ref:.github/pr-gate/risk-policy.toml"', body, name)
            self.assertIn('cp "$src/gate/risk-policy.toml"', body, name)
            self.assertNotIn("cp .github/pr-gate/risk-policy.toml", body, name)
            # A failed base fetch must stop the step, not fall back to the PR's merge commit.
            self.assertNotIn("&& ref=FETCH_HEAD", body, name)


class RunnerCostTest(unittest.TestCase):
    # Every job bills at least one minute, so the short jobs run on the runner a third the price.
    def setUp(self):
        self.jobs = jobs(WORKFLOW.read_text(encoding="utf-8"))

    def test_every_job_runs_on_slim_within_its_cap(self):
        # The review and fix agents mostly wait on a model API, so they too run at a third the price.
        for name in ("attribution", "classify", "review-pass", "review", "fix", "push-fix"):
            self.assertIn("    runs-on: ubuntu-slim\n", self.jobs[name], name)
        for name in ("review-pass", "review", "fix"):
            self.assertIn("    timeout-minutes: 15\n", self.jobs[name], name)

    def test_slim_jobs_time_out_within_the_slim_job_cap(self):
        # ubuntu-slim stops any job at 15 minutes; a larger timeout-minutes would only mislead.
        for name, body in self.jobs.items():
            if "    runs-on: ubuntu-slim\n" in body:
                minutes = re.search(r"^    timeout-minutes: (\d+)$", body, flags=re.MULTILINE).group(1)
                self.assertLessEqual(int(minutes), 15, name)

    def test_attribution_job_checks_direct_pushes_only(self):
        # On PRs it is skipped (and still reports SKIPPED); merge pushes were checked on the PR.
        condition = self.jobs["attribution"].split("    runs-on:", 1)[0]

        self.assertIn("github.event_name == 'push' &&", condition)
        self.assertIn("!(startsWith(github.event.head_commit.message, 'Merge pull request #') &&", condition)
        self.assertIn("github.event.head_commit.committer.username == 'web-flow')", condition)

    def test_classify_checks_pr_attribution_after_labelling(self):
        classify = self.jobs["classify"]
        check = 'check_attribution" --range "origin/$BASE_REF..HEAD"'

        self.assertIn(check, classify)
        self.assertIn("PR_BODY: ${{ github.event.pull_request.body }}", classify)
        self.assertLess(classify.index("name: Label and comment"), classify.index(check))

    def test_classify_lists_shortcuts_in_the_comment_and_fails_only_when_asked(self):
        classify = self.jobs["classify"]
        text = WORKFLOW.read_text(encoding="utf-8")

        self.assertRegex(text, r"(?s)      shortcut_check:.{,320}default: warn\n")
        self.assertIn("for f in classify check_attribution check_shortcuts", classify)
        self.assertIn("if: inputs.shortcut_check == 'fail' && steps.shortcuts.outputs.found != '0'", classify)
        order = [classify.index(name) for name in ("id: shortcuts", "Label and comment", "Fail on shortcuts")]
        self.assertEqual(order, sorted(order))


class FixJobTest(unittest.TestCase):
    def setUp(self):
        self.fix = jobs(WORKFLOW.read_text(encoding="utf-8"))["fix"]

    def test_installs_the_repos_dependencies_before_the_agent_runs(self):
        # Without them the agent cannot run the tests it is told to make pass, and gives up.
        self.assertLess(self.fix.index("uv sync --frozen"), self.fix.index(AGENT))

    def test_agent_may_run_the_tests_through_uv(self):
        self.assertIn("Bash(uv run pytest:*)", self.fix)
        self.assertIn("Bash(uv run python -m pytest:*)", self.fix)

    def test_agent_authors_the_fix_itself(self):
        # A repo's agent instructions may say to delegate code to a lane; none exists in CI.
        self.assertIn("even if the repo's agent instructions", self.fix)

    def test_a_refused_fix_keeps_the_agent_log(self):
        self.assertIn('echo "refused=true" >> "$GITHUB_OUTPUT"', self.fix)
        upload = self.fix.index("if: steps.verify.outputs.refused == 'true'")
        self.assertIn("steps.claude.outputs.execution_file", self.fix[upload:])

    def test_antigravity_fix_agent_may_run_any_command(self):
        # The fix agent runs unattended with no one to approve a command prompt; a narrow list
        # auto-denies any command it did not foresee and the fix is refused. The deny rules keep
        # the OAuth token and its directory unreachable.
        self.assertIn('"command(*)"', self.fix)

    def test_antigravity_fix_agent_protects_the_token_without_skipping_permissions(self):
        self.assertIn("printf '%s' \"$ANTIGRAVITY_OAUTH_TOKEN\"", self.fix)
        self.assertLess(
            self.fix.index("printf '%s' \"$ANTIGRAVITY_OAUTH_TOKEN\""),
            self.fix.index("unset ANTIGRAVITY_OAUTH_TOKEN"),
        )
        for rule in (
            '"read_file(" + $token + ")"',
            '"write_file(" + $token + ")"',
            '"read_file(" + $gemini + ")"',
            '"command(regex:.*antigravity-oauth-token.*)"',
            '"command(regex:.*[.]gemini.*)"',
            '"command(regex:.*ANTIGRAVITY_OAUTH_TOKEN.*)"',
            '"command(regex:.*(printenv|/proc/).*)"',
            '"command(regex:.*(-exec|-execdir|-ok|-okdir|--pre).*)"',
        ):
            self.assertIn(rule, self.fix)
        self.assertNotIn("--dangerously-skip-permissions", self.fix)

    def test_a_refused_fix_surfaces_an_agent_permission_denial(self):
        self.assertIn("jetski:|no output produced|auto-denied|required the .* permission", self.fix)
        self.assertIn("expected exactly one new commit, found $new$(agent_detail)", self.fix)
        self.assertIn("PROVIDER: ${{ inputs.review_provider }}", self.fix)


class BunInstallTest(unittest.TestCase):
    # The agent action installs Bun from one GitHub release URL with no retry; a 504 there failed
    # every review on 2026-11-08. The gate installs Bun itself and hands the action the binary.
    def setUp(self):
        self.agent_jobs = {n: b for n, b in jobs(WORKFLOW.read_text(encoding="utf-8")).items() if AGENT in b}

    def test_every_agent_job_installs_bun_before_the_agent(self):
        self.assertTrue(self.agent_jobs)
        for name, body in self.agent_jobs.items():
            self.assertIn("id: bun\n", body, name)
            self.assertLess(body.index("id: bun\n"), body.index(AGENT), name)

    def test_every_agent_step_uses_the_installed_bun(self):
        for name, body in self.agent_jobs.items():
            agent_steps = body.split(AGENT)[1:]
            for step in agent_steps:
                self.assertIn("path_to_bun_executable: ${{ steps.bun.outputs.path }}", step.split("\n      - ")[0], name)

    def test_install_retries_two_sources_and_runs_only_a_verified_binary(self):
        for name, body in self.agent_jobs.items():
            self.assertIn("--retry-all-errors", body, name)
            self.assertIn("https://registry.npmjs.org/@oven/bun-linux-x64/-/bun-linux-x64-", body, name)
            self.assertIn("https://github.com/oven-sh/bun/releases/download/", body, name)
            self.assertRegex(body, r"BUN_SHA256: [0-9a-f]{64}\n", name)
            self.assertIn('sha256sum -c --status', body, name)


class CallerPermissionsTest(unittest.TestCase):
    def test_every_job_asks_for_no_more_than_the_example_caller_grants(self):
        # A called workflow's jobs cannot exceed the caller's GITHUB_TOKEN permissions.
        granted = permissions(header(CALLER.read_text(encoding="utf-8")), "")
        text = WORKFLOW.read_text(encoding="utf-8")
        requests = {"(top level)": permissions(header(text), "")}
        requests.update({name: permissions(body, "    ") for name, body in jobs(text).items()})

        for name, asked in requests.items():
            for scope, level in asked.items():
                have = PERMISSION_RANK[granted.get(scope, "none")]
                self.assertGreaterEqual(have, PERMISSION_RANK[level], f"{name}: {scope}: {level}")

    def test_example_caller_uses_the_reusable_workflow_and_passes_secrets_by_name(self):
        # `secrets: inherit` stops at the owner boundary, so a caller in another owner would run
        # the gate with empty secrets and the review would skip while reporting pass.
        text = CALLER.read_text(encoding="utf-8")

        self.assertIn("uses: Hus-Mek/pr-gate-action/.github/workflows/gate.yml@v1", text)
        self.assertNotIn("secrets: inherit", text)
        for name in (
            "CLAUDE_CODE_OAUTH_TOKEN",
            "ANTIGRAVITY_OAUTH_TOKEN",
            "OPENROUTER_API_KEY",
            "PR_GATE_PUSH_TOKEN",
        ):
            self.assertIn(f"{name}: ${{{{ secrets.{name} }}}}", text)
        self.assertIn("review_provider: google", text)
        self.assertRegex(text, r"(?m)^concurrency:")


class OpenRouterReviewTest(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)

    def step(self, job, name):
        matches = [step for step in steps(self.jobs[job]) if step.startswith(f"name: {name}\n")]
        self.assertEqual(len(matches), 1, f"{job}: {name}")
        return matches[0]

    def test_review_provider_input_defaults_to_google(self):
        self.assertRegex(
            header(self.text),
            r"review_provider:\n(?:        .*\n)*        default: google\n",
        )

    def test_antigravity_model_input_defaults_and_reaches_every_cli_call(self):
        match = re.search(r"^      antigravity_model:\n((?:        .*\n)+)", header(self.text), flags=re.MULTILINE)
        self.assertIsNotNone(match)
        block = match.group(1)
        self.assertIn("        type: string\n", block)
        self.assertIn("        required: false\n", block)
        self.assertIn("        default: gemini-4-neon-high\n", block)
        self.assertIn("agy --model", block)
        self.assertIn("claude-opus-5-5-high", block)
        for job in ("review-pass", "review"):
            step = self.step(job, "Review with the AI provider")
            self.assertIn("ANTIGRAVITY_MODEL: ${{ inputs.antigravity_model }}", step, job)
            self.assertIn('--model "$ANTIGRAVITY_MODEL"', step, job)
            self.assertNotIn("--model gemini-4-neon-high", step, job)
        fix_agent = self.step("fix", "Fix the blocking findings with the AI provider")
        self.assertIn("ANTIGRAVITY_MODEL: ${{ inputs.antigravity_model }}", fix_agent)
        self.assertIn('--model "$ANTIGRAVITY_MODEL"', fix_agent)
        self.assertNotIn("--model gemini-4-neon-high", fix_agent)

    def test_review_tries_each_antigravity_model_then_claude_code(self):
        match = re.search(r"^      antigravity_fallback_model:\n((?:        .*\n)+)", header(self.text), flags=re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertIn("        required: false\n", match.group(1))
        self.assertIn("        default: claude-opus-5-5-high\n", match.group(1))
        loop = 'for ANTIGRAVITY_MODEL in "$ANTIGRAVITY_MODEL" ${ANTIGRAVITY_FALLBACK_MODEL:+"$ANTIGRAVITY_FALLBACK_MODEL"}; do'
        claude_models = {"review-pass": "claude-opus-5-5", "review": "${{ env.TIER == '2' && 'claude-opus-5-5' || 'claude-sonnet-5-5' }}"}
        for job, model in claude_models.items():
            step = self.step(job, "Review with the AI provider")
            self.assertIn("ANTIGRAVITY_FALLBACK_MODEL: ${{ inputs.antigravity_fallback_model }}", step, job)
            self.assertIn(f"CLAUDE_FALLBACK_MODEL: {model}", step, job)
            self.assertIn(loop, step, job)
            fallback = step.index('CLAUDE_CODE_OAUTH_TOKEN="$CLAUDE_FALLBACK_TOKEN"')
            self.assertLess(step.index(loop), fallback, job)
            self.assertIn("env -u ANTHROPIC_BASE_URL -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY -u ANTHROPIC_MODEL", step, job)
            self.assertIn('--model "$CLAUDE_FALLBACK_MODEL"', step[fallback:], job)
            self.assertIn('--allowedTools "Read,Grep,Glob"', step[fallback:], job)
            install = self.step(job, "Install Claude Code")
            self.assertIn("inputs.review_provider != 'claude'", install.splitlines()[1], job)
        fix_agent = self.step("fix", "Fix the blocking findings with the AI provider")
        self.assertIn("ANTIGRAVITY_FALLBACK_MODEL: ${{ inputs.antigravity_fallback_model }}", fix_agent)
        self.assertIn(loop, fix_agent)
        # The fix agent writes to the tree: retry only a spent quota that left the tree untouched.
        self.assertIn("RESOURCE_EXHAUSTED", fix_agent)
        self.assertIn("git status --porcelain", fix_agent)

    def test_fix_agent_falls_back_to_claude_code_only_on_spent_quota_with_a_clean_tree(self):
        fix_agent = self.step("fix", "Fix the blocking findings with the AI provider")
        self.assertIn('grep -q RESOURCE_EXHAUSTED "$RUNNER_TEMP/agy-attempt.log"', fix_agent)
        self.assertIn('[ "$(git rev-parse HEAD)" != "$HEAD_SHA" ]', fix_agent)
        fallback = fix_agent.index('if [ "$retry" = true ]; then')
        claude = fix_agent[fallback:].split("          else\n            unset")[0]
        self.assertIn("::error::", claude)
        self.assertLess(claude.index('rm -rf "$HOME/.gemini"'), claude.index("claude -p"))
        self.assertIn("env -u ANTHROPIC_BASE_URL -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY -u ANTHROPIC_MODEL", claude)
        self.assertIn('CLAUDE_CODE_OAUTH_TOKEN="$CLAUDE_FALLBACK_TOKEN"', claude)
        self.assertIn('--model "$CLAUDE_FALLBACK_MODEL" --max-turns 60', claude)
        self.assertIn('--allowedTools "$tools"', claude)
        self.assertIn("CLAUDE_FALLBACK_MODEL: ${{ env.TIER == '1' && 'claude-sonnet-5-5' || 'claude-opus-5-5' }}", fix_agent)
        verify = self.step("fix", "Verify the fix commit")
        self.assertIn("QUOTA: ${{ steps.provider.outputs.quota }}", verify)
        self.assertIn('refuse "the model quota is spent', verify)

    def test_only_the_claude_code_review_and_fix_agent_steps_get_the_optional_key(self):
        self.assertEqual(self.text.count("secrets.OPENROUTER_API_KEY"), 4)
        for job in ("review-pass", "review"):
            step = self.step(job, "Review with the AI provider")
            self.assertIn("ANTHROPIC_AUTH_TOKEN: ${{ secrets.OPENROUTER_API_KEY }}", step)
            self.assertIn("ANTHROPIC_BASE_URL: https://openrouter.ai/api", step)
            self.assertIn('ANTHROPIC_API_KEY: ""', step)
            self.assertIn("ANTHROPIC_MODEL: google/gemini-4-neon", step)
            self.assertIn("ANTIGRAVITY_OAUTH_TOKEN: ${{ secrets.ANTIGRAVITY_OAUTH_TOKEN }}", step)
            self.assertEqual(
                re.findall(r"secrets\.[A-Z_]+", step),
                ["secrets.ANTIGRAVITY_OAUTH_TOKEN", "secrets.CLAUDE_CODE_OAUTH_TOKEN", "secrets.OPENROUTER_API_KEY"],
                job,
            )
            # The Claude Code fallback gets the token under its own name; Antigravity never sees it.
            self.assertIn("CLAUDE_FALLBACK_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}", step, job)
            self.assertIn('env -u CLAUDE_FALLBACK_TOKEN "$HOME/.local/bin/agy"', step, job)
            # A model that hangs instead of failing must not use up the job: each attempt has a limit.
            self.assertIn('if timeout 300 env -u CLAUDE_FALLBACK_TOKEN "$HOME/.local/bin/agy"', step, job)
            self.assertNotIn("GH_TOKEN", step, job)
            self.assertNotIn("github.token", step, job)
            self.assertIn("claude -p", step)
            self.assertIn("--model google/gemini-4-neon", step)
            self.assertIn('--allowedTools "Read,Grep,Glob"', step)
        fix_agent = self.step("fix", "Fix the blocking findings with the AI provider")
        self.assertEqual(
            re.findall(r"secrets\.[A-Z_]+", fix_agent),
            ["secrets.ANTIGRAVITY_OAUTH_TOKEN", "secrets.CLAUDE_CODE_OAUTH_TOKEN", "secrets.OPENROUTER_API_KEY"],
        )
        self.assertNotIn("GH_TOKEN", fix_agent)
        self.assertNotIn("github.token", fix_agent)
        # Antigravity and OpenRouter runs never see the Claude subscription token.
        self.assertIn("CLAUDE_FALLBACK_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}", fix_agent)
        self.assertIn('env -u CLAUDE_FALLBACK_TOKEN "$HOME/.local/bin/agy"', fix_agent)
        self.assertLess(fix_agent.index("unset CLAUDE_FALLBACK_TOKEN"), fix_agent.index("--model google/gemini-4-neon --max-turns"))

    def test_google_provider_runs_antigravity_cli_with_restored_token(self):
        for job in ("review-pass", "review"):
            step = self.step(job, "Review with the AI provider")
            self.assertIn('if [ "$REVIEW_PROVIDER" = "google" ]; then', step, job)
            self.assertIn("antigravity-oauth-token", step, job)
            self.assertIn("antigravity.google/cli/install.sh", step, job)
            self.assertIn('-p "$PROMPT" --output-format json --model "$ANTIGRAVITY_MODEL"', step, job)
            self.assertIn("--json-schema", step, job)
            self.assertIn("read_file(*)", step, job)
            self.assertIn(".structured_output.findings?", step, job)
            self.assertIn("fromjson?", step, job)
            self.assertNotIn("--mode auto", step, job)
            self.assertIn("ANTIGRAVITY_OAUTH_TOKEN is not set; skipping AI review", step, job)
        fix_agent = self.step("fix", "Fix the blocking findings with the AI provider")
        self.assertIn('if [ "$REVIEW_PROVIDER" = "google" ]; then', fix_agent)
        self.assertIn("antigravity-oauth-token", fix_agent)
        self.assertIn("read_file(*)", fix_agent)
        self.assertNotIn("--mode auto", fix_agent)
        self.assertIn("ANTIGRAVITY_MODEL: ${{ inputs.antigravity_model }}", fix_agent)
        self.assertIn('--model "$ANTIGRAVITY_MODEL"', fix_agent)

    def test_claude_code_review_model_and_tools_are_pinned(self):
        for job in ("review-pass", "review"):
            step = self.step(job, "Review with the AI provider")
            self.assertIn("ANTHROPIC_MODEL: google/gemini-4-neon", step, job)
            self.assertIn("--model google/gemini-4-neon", step, job)
            self.assertIn("--output-format text", step, job)
            self.assertIn('--allowedTools "Read,Grep,Glob"', step, job)
            self.assertNotIn("OPENCODE_CONFIG_CONTENT", step, job)
            self.assertIn(
                "npm install --global --no-fund --no-audit @anthropic-ai/claude-code@2.1.347",
                self.jobs[job],
                job,
            )
            cleanup = self.step(job, "Remove repository agent config and instructions")
            self.assertIn("-name CLAUDE.md", cleanup, job)
            self.assertIn("-name .claude", cleanup, job)

    def test_claude_only_steps_are_disabled_for_non_claude_providers(self):
        for job in ("review-pass", "review"):
            token = self.step(job, "Check for the Claude review token")
            self.assertIn("if: inputs.review_provider == 'claude'", token, job)
            for step in steps(self.jobs[job]):
                if "uses: anthropics/claude-code-action@" in step:
                    self.assertIn("inputs.review_provider == 'claude'", step.splitlines()[1], job)
        self.assertIn("inputs.review_provider == 'claude'", self.step("review-pass", "Install Bun (pinned hash; npm registry, then GitHub release)"))
        self.assertIn("inputs.review_provider == 'claude'", self.step("review", "Install Bun (pinned hash; npm registry, then GitHub release)"))

    def test_only_claude_prompts_tell_the_agent_to_post_comments(self):
        claude_review = next(step for step in steps(self.jobs["review"]) if "uses: anthropics/claude-code-action@" in step)
        self.assertIn("mcp__github_inline_comment__create_inline_comment", claude_review)
        self.assertIn("gh pr comment", claude_review)
        for job in ("review-pass", "review"):
            claude = next(step for step in steps(self.jobs[job]) if "uses: anthropics/claude-code-action@" in step)
            if job == "review-pass":
                self.assertIn("findings.json", claude, job)
            review = self.step(job, "Review with the AI provider")
            self.assertIn("Do not post anything to GitHub", review, job)
            self.assertIn("JSON list of objects", review, job)
            self.assertNotIn("mcp__github_inline_comment", review, job)
            self.assertNotIn("gh pr comment", review, job)

    def test_every_review_prompt_covers_comments_that_excuse_a_workaround(self):
        self.assertEqual(self.text.count("an added comment that excuses a workaround"), 4)

    def test_missing_key_is_skipped_and_empty_answers_fail_closed(self):
        for job in ("review-pass", "review"):
            review = self.step(job, "Review with the AI provider")
            self.assertIn('if [ -z "$ANTHROPIC_AUTH_TOKEN" ]; then', review, job)
            self.assertIn("::notice::OPENROUTER_API_KEY is not set; skipping AI review", review, job)
            self.assertIn('echo "ran=false" >> "$GITHUB_OUTPUT"', review, job)
            self.assertIn('echo "ran=true" >> "$GITHUB_OUTPUT"', review, job)
            self.assertLess(review.index("ran=false"), review.index("claude -p"), job)
            parse = self.step(job, "Parse the Claude Code answer")
            self.assertIn("if: steps.claudecode.outputs.ran == 'true'", parse, job)
            self.assertIn("findings_from_answer", parse, job)
            self.assertIn("--out findings.json", parse, job)

    def test_review_pass_uploads_claude_code_findings_for_the_agree_step(self):
        review_pass = self.jobs["review-pass"]
        self.assertIn("findings_from_answer", review_pass)
        upload = next(step for step in steps(review_pass) if "actions/upload-artifact@v4" in step)
        self.assertIn("steps.claudecode.outputs.ran == 'true'", upload)
        require = self.step("review-pass", "Require findings.json")
        self.assertIn("steps.claudecode.outputs.ran == 'true'", require)
        self.assertIn("findings-pass-${{ matrix.pass }}", upload)

    def test_t3_review_downloads_and_agrees_both_claude_code_passes(self):
        review = self.jobs["review"]
        for number in (1, 2):
            download = next(
                step for step in steps(review)
                if "actions/download-artifact@v4" in step and f"name: findings-pass-{number}" in step
            )
            self.assertIn("needs.review-pass.outputs.ran == 'true'", download)
        post = self.step("review", "Post the findings both passes agree on")
        self.assertIn("needs.review-pass.outputs.ran == 'true'", post)
        self.assertIn('PROVIDER: ${{ inputs.review_provider }}', post)
        self.assertIn('passes="2 OpenRouter passes"', post)
        self.assertIn('passes="2 Google passes"', post)
        self.assertIn('passes="2 Opus passes"', post)
        self.assertIn("$RUNNER_TEMP/pass-1/findings.json", post)
        self.assertIn("$RUNNER_TEMP/pass-2/findings.json", post)
        self.assertIn("$RUNNER_TEMP/gate/agree", post)

    def test_t1_t2_claude_code_findings_are_posted_with_provider_label(self):
        parse = self.step("review", "Parse the Claude Code answer")
        self.assertIn("findings_from_answer", parse)
        self.assertIn("--out findings.json", parse)
        post = self.step("review", "Post the AI review findings")
        self.assertIn("if: steps.claudecode.outputs.ran == 'true'", post)
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", post)
        self.assertIn("pulls/$PR/comments", post)
        self.assertIn("gh pr comment", post)
        self.assertIn("OpenRouter", post)
        self.assertIn('PROVIDER: ${{ inputs.review_provider }}', post)
        self.assertIn("no confirmed issues", post)
        self.assertIn("findings.json", post)

    def test_review_pass_claude_code_checks_out_gate_scripts_only_when_it_ran(self):
        review_pass = self.jobs["review-pass"]
        self.assertIn(GATE_CHECKOUT, review_pass)
        checkout = next(step for step in steps(review_pass) if GATE_CHECKOUT in step)
        self.assertIn("if: steps.claudecode.outputs.ran == 'true'", checkout)
        install = self.step("review-pass", "Install the gate scripts and the base branch's policy")
        self.assertIn("if: steps.claudecode.outputs.ran == 'true'", install)
        install_review = self.step("review", "Install the gate scripts and the base branch's policy")
        self.assertIn("steps.claudecode.outputs.ran == 'true'", install_review)
        self.assertIn("needs.review-pass.outputs.ran == 'true'", install_review)
        self.assertIn("steps.token.outputs.present == 'true'", install_review)

    def test_base_branch_fetch_falls_back_to_an_unpersisted_token(self):
        install = "Install the gate scripts and the base branch's policy"
        plain = 'git fetch -q --depth=1 origin "$BASE_REF"'
        fallback = 'git fetch -q --depth=1 "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" "$BASE_REF"'
        for job in ("review-pass", "review"):
            step = self.step(job, install)
            self.assertIn("GH_TOKEN: ${{ github.token }}", step, job)
            self.assertIn(plain, step, job)
            self.assertIn(fallback, step, job)
            self.assertLess(step.index(plain), step.index(fallback), job)
        for job in ("classify", "fix"):
            step = self.step(job, install)
            self.assertNotIn("GH_TOKEN", step, job)
            self.assertNotIn("x-access-token", step, job)

    def test_fix_job_runs_on_openrouter(self):
        self.assertNotIn("review_provider != 'openrouter'", self.jobs["fix"].split("    runs-on:", 1)[0])
        token = self.step("fix", "Check for the review and push tokens")
        self.assertIn('if [ "$PROVIDER" = openrouter ]; then', token)
        self.assertIn("OPENROUTER_KEY", token)
        self.assertIn("ANTIGRAVITY_TOKEN", token)
        self.assertIn("PR_GATE_PUSH_TOKEN", token)
        install = self.step("fix", "Install Claude Code for the fix agent")
        self.assertIn("if: steps.findings.outputs.ready == 'true' && inputs.review_provider != 'claude'", install)
        self.assertIn("@anthropic-ai/claude-code@2.1.347", install)
        agent = self.step("fix", "Fix the blocking findings with the AI provider")
        self.assertIn("if: steps.findings.outputs.ready == 'true' && inputs.review_provider != 'claude'", agent)
        self.assertIn("ANTHROPIC_BASE_URL: https://openrouter.ai/api", agent)
        self.assertIn("ANTHROPIC_AUTH_TOKEN: ${{ secrets.OPENROUTER_API_KEY }}", agent)
        self.assertIn("claude -p", agent)
        self.assertIn("--model google/gemini-4-neon", agent)
        self.assertIn("Read,Edit,Write,Grep,Glob", agent)
        self.assertIn("even if the repo's agent instructions", agent)
        self.assertNotIn("fix job is skipped", self.text)
        verify = self.step("fix", "Verify the fix commit")
        self.assertIn("inputs.review_provider != 'claude' && steps.provider.outcome || steps.claude.outcome", verify)
        t3_notice = self.step("review", "Note that a T3 AI review did not run")
        self.assertIn("needs.review-pass.outputs.ran != 'true'", t3_notice)
        self.assertIn("inputs.review_provider != 'claude'", t3_notice)

    def test_a_failed_blocking_inline_post_fails_the_gate_after_the_summary(self):
        provider = self.step("review", "Post the AI review findings")
        agreed = self.step("review", "Post the findings both passes agree on")
        for name, post in (("provider", provider), ("agreed", agreed)):
            self.assertIn("failed_blocking=0", post, name)
            self.assertIn('startswith("issue (blocking):")', post, name)
            self.assertIn("failed_blocking=$((failed_blocking + 1))", post, name)
            self.assertIn('echo "::error::', post, name)
            self.assertIn("exit 1", post, name)
            self.assertLess(post.rindex("gh pr comment"), post.rindex("exit 1"), name)
        self.assertIn('if [ "$failed_blocking" -gt 0 ]; then', provider)
        self.assertIn('[ "$PROVIDER" != "claude" ] && [ "$failed_blocking" -gt 0 ]', agreed)

    def test_blocking_count_covers_every_provider_path(self):
        count = self.step("review", "Count blocking findings on the head commit")
        self.assertIn("steps.token.outputs.present == 'true'", count)
        self.assertIn("steps.claudecode.outputs.ran == 'true'", count)
        self.assertIn("needs.review-pass.outputs.ran == 'true'", count)
        self.assertIn("steps.reuse.outcome == 'success'", count)

    def test_only_unresolved_blocking_threads_on_the_head_count(self):
        # Resolving a thread dismisses its finding: the gate and the fix agent both skip it.
        for job, name in (("review", "Count blocking findings on the head commit"), ("fix", "Write the blocking findings")):
            step = self.step(job, name)
            self.assertIn("reviewThreads(first: 100, after: $endCursor)", step, job)
            self.assertIn("select(.isResolved | not)", step, job)
            self.assertIn('.originalCommit.oid == env.HEAD_SHA and .author.login == "github-actions"', step, job)
            self.assertNotIn("pulls/$PR/comments", step, job)

    def test_a_rerun_recounts_without_a_new_review(self):
        reuse = self.step("review", "Find this head's posted review (a re-run only recounts)")
        self.assertIn("if: github.run_attempt > 1", reuse)
        self.assertIn("continue-on-error: true", reuse)
        self.assertIn("uses: actions/download-artifact@v4", reuse)
        self.assertIn("name: review-posted", reuse)
        marker = self.step("review", "Record that this head's review is posted")
        self.assertIn("steps.reuse.outcome != 'success'", marker)
        self.assertIn("uses: actions/upload-artifact@v4", marker)
        self.assertIn("name: review-posted", marker)
        names = [s.splitlines()[0] for s in steps(self.jobs["review"])]
        self.assertLess(names.index(reuse.splitlines()[0]), names.index("name: Check for the Claude review token"))
        self.assertLess(names.index(marker.splitlines()[0]), names.index("name: Count blocking findings on the head commit"))
        for name in ("Check for the Claude review token", "Install Claude Code", "Prepare the PR diff for the review CLI",
                     "Remove repository agent config and instructions", "Review with the AI provider",
                     "Post the findings both passes agree on"):
            self.assertIn("steps.reuse.outcome != 'success'", self.step("review", name), name)

    def test_a_failed_save_of_the_posted_review_does_not_fail_the_gate(self):
        # The copy only saves a re-run from reviewing again; the findings are already on the PR.
        self.assertIn("continue-on-error: true", self.step("review", "Record that this head's review is posted"))


if __name__ == "__main__":
    unittest.main()
