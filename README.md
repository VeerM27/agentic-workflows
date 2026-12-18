# agentflow

I built agentflow so a team of AI agents can pass work to each other and build a product, while I
approve every major step.

I describe each agent once in YAML: its instructions, the arguments it takes (text, files, images),
its tools, and the **Claude Code skills** it should use. Workflows chain agents into steps. Each step
can have a **checker agent** that sends the work back until it passes, can try **several variants**
in parallel, and ends at a **checkpoint** where I approve, pick a variant, or ask for changes in my
own words.

```
brief + photos + industry
   |
   v
product_planner --> ux_designer x3 variants <-> design_reviewer --> you pick one --> frontend_engineer <-> code_reviewer --> qa_tester
   (you approve)       (each checked, side-by-side gallery)            (you approve)        (you approve)             (you approve)
```

**It runs on a Claude subscription (Pro/Max) through Claude Code, so you don't need an API key.**
There's also an API-key backend (`backend: api` in `agentflow.yaml`).

| Included workflow | What it does |
|---|---|
| `workflows/scroll_landing.yaml` | idea and product photos, then skill audit, brief review, plan, design, build, check, security and final review |
| `workflows/webapp.yaml` | brief, then spec, design (N variants), build and QA |
| `workflows/design_only.yaml` | text and/or images in, designed pages out (N variants), checked against design principles |
| `workflows/palettes.yaml` | N accessible colour palettes with font pairings and a visual preview |
| `workflows/svg_scroll_animation.yaml` | scroll-driven SVG animations (N takes), checked for motion quality, performance and accessibility |

To set it up for your own work, and to keep it easy to maintain as models and skills change, see
**[docs/SETUP.md](docs/SETUP.md)**.

## Quick start (Pro plan)

```bash
pip install -e '.[render,dev]'
```

```bash
claude auth login          # once, with your Claude Pro/Max account
```

```bash
agentflow doctor           # checks Claude Code login, screenshots, skills
```

```bash
agentflow run workflows/scroll_landing.yaml \
  -i idea="Landing page for our trail shoe: as you scroll, the shoe is built from its materials" \
  -i photos=shoe-side.jpg,shoe-sole.jpg,materials.jpg -i industry=ecommerce-retail
```

```bash
agentflow serve ~/agentflow-runs/<run>    # view the finished page
```

### The scroll-landing pipeline

| # | Step | Agent | Model | You see |
|---|---|---|---|---|
| 0 | Skill audit | `skill_auditor` | fast | updates, redundancies and gaps in every agent's skills; continue, update, or stop |
| 1 | Brief review | `brief_reviewer` | fast | `docs/brief-review.md` (fixes, suggestions, questions) and `docs/brief.md` |
| 2 | Plan | `planner` | fast | `docs/plan.md`: storyboard plus an ordered task list for each agent |
| 3 | Design | `landing_designer` | default | `design/`: tokens, a frame per scroll stage, SVG parts |
| 4 | Build | `landing_coder` | default | `site/`: the working page |
| 5 | Check | `page_checker` | fast | `reports/check.md` |
| 6 | Security | `security_reviewer` | fast | `reports/security.md` |
| 7 | Final review | `final_reviewer` | fast | `reports/final.md`, then "ready to view" |

Steps 5 to 7 only report. At each one you approve, or send specific fixes (or `all`) to the coder,
who fixes them in the same session. Then the check runs again.

`default` and `fast` are model aliases in `agentflow.yaml` (Opus and Sonnet out of the box). Every
agent names one of them.

**Pro-plan usage.** Runs count towards the same usage limits as your claude.ai chats (a 5-hour window
plus a weekly limit). If a limit is reached mid-run, the run pauses and saves everything.
`agentflow resume <run>` carries on in the same agent session after the reset. I'd use one variant
at a time and keep the skill audit on `on_change`, so it only runs when something changed.

At each checkpoint you see a summary, the reviewer verdicts, and a gallery page
(`runs/<run>/checkpoints/<step>.html`) with every variant side by side. Then:

```
  a [variant]            approve (and continue with that variant)
  r [variant] <feedback> request changes (the agent revises, the reviewer re-checks)
  s                      stop here (resume later)
```

If you'd rather not wait at the terminal, set `approvals.mode: pause` (or pass
`--approve-mode pause`). The run saves itself and exits at each checkpoint, a notification can go
to your phone or Slack, and you carry on whenever you're ready:

```bash
agentflow resume runs/20261102-142501-webapp --choose v2
```

```bash
agentflow resume runs/20261102-142501-webapp --feedback "warmer palette, larger headings"
```

A run that crashes, loses its network connection or is stopped with Ctrl-C resumes the same way.

## Commands

| Command | Purpose |
|---|---|
| `agentflow run WORKFLOW -i name=value ... [--inputs-file f.yaml] [--dry-run] [--approve-mode terminal\|pause\|auto] [-y]` | Run a workflow |
| `agentflow resume RUN_DIR [--approve] [--choose v2] [--feedback "..." --lane v2]` | Continue a paused, stopped or crashed run |
| `agentflow validate WORKFLOW` | Check references, arguments and skills (works in CI) |
| `agentflow agents` | List agents with their inputs, tools, skills and resolved model |
| `agentflow profiles` | List profile libraries (industries) |
| `agentflow skills list\|sync\|update [names]\|verify` | Manage pinned Claude Code skills |
| `agentflow doctor` | Check Claude Code login, API-key leaks, screenshots, skills |
| `agentflow serve RUN_DIR` | View a finished page at http://127.0.0.1:8000 |
| `agentflow screenshot`, `agentflow contrast`, `agentflow image ...` | Helpers the agents use (you can too) |

## How it fits together

```
agentflow.yaml            your settings: model aliases, house style, approvals, notifications
profiles/house-style.md   your standing preferences, given to every agent
profiles/industries/*.md  industry profiles (audience, tone, conventions, compliance)
skills/skills.yaml        Claude Code skills you use (GitHub or local), pinned in skills.lock.json
skills/vendor/            the pinned skill files, committed so runs are reproducible
skills/local/             your own skills
agents/*.yaml             one file per specialist
workflows/*.yaml          pipelines of steps
runs/<run>/               workspace/, checkpoints/, variants/, transcripts/, run.json, events.jsonl
```

### Agents

```yaml
version: 1
name: svg_animator
role: producer                  # producer makes things; reviewer checks things
model: default                  # alias from agentflow.yaml or a full model ID
effort: high
screenshot_budget: 10           # optional: warn at 10 screenshots per turn, refuse after 20
tools: [list_files, read_file, write_file, edit_file, render_page, check_contrast]
skills: [svg-scroll-animation, frontend-design]
inputs:
  brief:      { type: text, required: true }
  references: { type: images }
  palette:    { type: text }
system_prompt: |
  You are a motion designer and creative developer...
```

If an agent leaves out `model`, it gets `defaults.model` from `agentflow.yaml`. I set it on every
agent anyway so it's obvious which ones run on Opus.

Input types are `text` (use `@file.md` to read from a file), `integer`, `file`, `image`, `images`
(local paths or URLs), and, for workflow inputs, `profile` (a name looked up in a folder such as
`profiles/industries`, or free text).

| Tool | What it does |
|---|---|
| `list_files`, `read_file` | Look at the shared workspace. Images come back so the agent can see them; `read_file` takes optional `offset` and `limit` (in lines) for big files |
| `write_file`, `edit_file`, `delete_file` | Change the workspace (paths can't escape it) |
| `render_page` | Screenshot an HTML file at any width. A plain call captures one 1280x800 viewport; `scroll_y` looks further down or steps through scroll animations frame by frame, and `full_page` gives a scaled-down layout overview (optional `render` extra) |
| `check_contrast` | Exact WCAG contrast ratios for colour pairs |
| `prepare_image` | Inspect, crop, resize, cut out plain backgrounds, export 1x/2x WebP with a `srcset`, strip metadata (never enlarges) |
| `read_skill_file` | Added automatically for agents with skills: read a skill's supporting files |

Producers finish with `complete_task` (summary, files, notes for the next agent). Reviewers finish
with `submit_review` (approve/revise plus issues with location and fix).

### Workflows

```yaml
version: 1
name: design-only
checkpoints: all              # all | none | [step ids]  (default from agentflow.yaml)
inputs:
  brief:    { type: text, required: true }
  industry: { type: profile, library: profiles/industries }
  variants: { type: integer, default: 1 }
steps:
  - id: design
    agent: ux_designer
    skills: [theme-factory]   # extra skills for this step only
    inputs:
      brief: ${inputs.brief}
      industry: ${inputs.industry}
    variants:
      count: ${inputs.variants}
      directions: ${inputs.directions}   # optional; built-in distinct directions fill the rest
    review:
      agent: design_reviewer
      max_rounds: 3
      on_reject: continue      # or fail
      fresh_each_round: false  # true: a new reviewer every round instead of resuming the last one
    checkpoint: true           # per-step override
```

Later steps refer to earlier ones with `${steps.<id>.handoff}` (summary, files, notes, review
outcome, your feedback) or `.summary`, `.files`, `.notes`, `.verdict`, `.issues`.

In review rounds 2 and later I resume the same reviewer with the producer's updated hand-off, so it
re-checks its own issues and only re-renders what changed instead of reading everything again. Set
`fresh_each_round: true` when you want independent eyes every round. After `agentflow resume` the
reviewer always starts fresh, because live reviewers aren't saved.

**Variants** run in parallel, each in its own copy of the workspace with its own creative direction
and review loop. The one you choose becomes the main workspace. The others stay in
`runs/<run>/variants/` for reference.

## How agents run

**`backend: claude-code` (the default)** runs each agent as a Claude Code session (`claude -p`) in its
workspace folder, on your subscription:
- The agent's instructions, your house style and its skills are added to the session.
- It only gets file tools (reviewers can't write), confined to the workspace, plus the
  `agentflow screenshot` / `agentflow contrast` helpers. Anything else is denied automatically.
- The hand-off comes back as JSON checked against a schema. Feedback and fixes resume the same session.
- `ANTHROPIC_API_KEY` is removed from the session's environment, so it can't switch to API billing.

**`backend: api`** calls the Claude API directly with an API key:

- Each agent runs its own tool-use loop over streamed requests, with adaptive thinking and an
  `effort` per agent.
- Prompt caching covers the system prompt (instructions, house style, skills) and the growing
  conversation. The cache lasts 5 minutes by default; set `defaults.cache_ttl: 1h` if you often
  take longer than that at a checkpoint (cache writes cost more, see `agentflow.yaml`).
- Refusal fallbacks are on by default (`fallbacks: "default"`): if a safety classifier declines
  a request, the API re-runs it on Anthropic's recommended fallback model. Turn them off with
  `defaults.fallbacks: false` or `--no-fallbacks`.
- Tool inputs are checked against their schemas before anything runs. A tool call cut off at the
  token limit is never run.
- Every request's model, the skills' commits, all conversations and all decisions are recorded in
  the run directory.

**Cost:** each step is one or more long agent conversations, and variants multiply that. A full
`webapp` run with 3 design variants can use several million tokens. `run.json` and the
end-of-run summary show what was actually used. I'd start with a single workflow and `--dry-run`.

## Development

```bash
pytest
```

The tests run offline: scripted agents (`tests/fakes.py`), the real SDK against a local mock of the
streaming API, and skill syncing against a local git repository.
