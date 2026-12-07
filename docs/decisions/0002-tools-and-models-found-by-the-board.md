# 0002: The board finds its tools and chooses the model for each kind of work

- Status: proposed
- Date: 2026-11-28
- Decided by: the project owner decided the direction on 2026-11-28. This record proposes the plan.

## Terms

- **Tool**: a coding agent program that the board starts on the agent host. Today: Claude Code, Codex, Antigravity and OpenCode. OpenCode runs the paid models of its OpenCode Go plan as a tool. Its free models run only the factory chat and small tasks (owner, 2026-11-29).
- **Agent host**: the computer or container where the tools run. The board reaches it only through the session script.
- **Session script**: `gemba/agents/agent_host/gemba-session`. It is the only entry of the board into the agent host.
- **Effort**: the reasoning effort of a model, such as low, high or xhigh. More effort gives a better answer and uses more of the plan.
- **Kind of work**: plan, small build, build, large build or review. "Build" alone is the build of normal size.
- **Artificial Analysis**: an independent company that measures models (https://artificialanalysis.ai). Its Intelligence Index is one score for each model. Its data also gives the cost to run that index for each model and effort.
- **Plan**: the monthly subscription of a tool. It has a usage limit, not a bill for each request.

## Problem

The board has three tool names and three model names in its code. Each tool runs one fixed model at one fixed effort for all work. Thus:

- A plan, a build and a review cost the same, although they do not need the same model.
- A new model is not used until a person changes the code. On 2026-11-28 Codex offered GPT-6.2-Sol, and the board started GPT-6.1-Sol.
- A user with other tools, or with one tool less, must change the code.
- Each tool gets updates. Some tools update themselves, and some do not. No record tells which version ran a session.

The owner wants the board to find the installed tools, to keep them updated, and to give each kind of work a model that is good enough at a cost that is not too high. A review must run on a top model, because the board merges after its review.

Each person who installs the board is affected.

## Decision

The work has three stages. Each stage is useful alone.

### Stage 1: the board finds the tools

- The session script gets the command `tools`. It reports, for each tool that the script can start: installed or not, the version, and signed in or not.
- The board reads this report each 10 minutes and keeps the latest one. The Departments page shows it to a person who can operate the board.
- The board gives no new session to a tool that is not installed or not signed in.
- The board does not sign in. Sign-in stays a step of the person who installs the board.
- The board can start only a tool that the session script has a start rule for. A new tool needs that rule first.

### Stage 2: the board chooses the model

- The command `tools` also reports the models and efforts that each tool offers. Codex and Antigravity have a command that lists them. Claude Code has none, so the script reports its model names `fable`, `opus`, `sonnet` and `haiku`. For OpenCode, the script reports only the paid models of the OpenCode Go plan, each with no effort and with each effort that OpenCode offers for it. The board does not choose the free models: they run only the factory chat and small tasks.
- The board gets the Intelligence Index and the cost to run it from the Artificial Analysis data service one time each day. It uses the key of the installation. The owner enters the key in Settings, Models. The page does not show the saved key. The board keeps the data in its database. The repository does not contain the data: the free terms of the service forbid a redistribution.
- **Cost** of a model and effort is the cost that Artificial Analysis paid to run its index on it, at the token prices of the maker. The price for each million tokens is not sufficient: a model has one price at each effort, but a higher effort uses more tokens. The tools run on plans, so this cost is a measure and not a bill: a lower cost uses less of the plan (owner, 2026-11-28).
- Each kind of work has two lines, as a chart of score against cost has: a minimum score and a maximum cost. The Settings page can change them.
- The minimum score is a part of the best score that the installed tools offer. The first values are: plan 85 percent, small build 40 percent, build 75 percent, large build 85 percent, review 85 percent.
- The maximum cost has the unit of the cost above. The first values are: plan 4000, small build 600, build 3000, large build 4000, review 4000. With the real data of 2026-11-29, these values keep out the top efforts, which cost two to six times more for a small gain.
- A build has three sizes, because one minimum for each build was too high for small work and too low for large work (owner, 2026-11-30). A small model does a small build well when a powerful model wrote an exact plan. An example is to run commands and to read their output in a search for a fault. A small model does not plan and does not review.
- The plan of an item tells the size of its build: small, normal or large. The agent that plans gives it with the plan. A plan with no size gives a build of normal size.
- With the first value of 90 percent, a review ran only on the most expensive model and effort. With the real data of 2026-11-29, 85 percent gives each of Claude Code, Codex and Antigravity a powerful model at a much lower cost.
- The choice has two steps. First, for each tool, the board chooses the model and effort with the best score between the two lines of the work. The board does not choose the cheapest one: each tool runs on a plan with a monthly price, so a better model of middle cost is the right one (owner, 2026-11-30). When each good model of a tool costs more than the maximum cost, the tool runs the cheapest good one, and it comes after the other tools.
- Second, of the tools below their usage ceiling, the board starts the one that used the smallest part of its plan. Each tool has its own plan, so the plan with the most room does the most work, and no plan stays unused (owner, 2026-11-30). A tool that gives no reading of its plan counts as not used. Tools with the same use share the work: the one with the fewest open sessions comes first.
- A plan can give each model its own allowance for a month, in dollars of use. OpenCode Go does this: on 2026-11-30 its 10 dollar plan gave 15 to 30 dollars to an expensive model and 100 dollars to a cheap one. An expensive model uses up such a plan in a few requests (owner, 2026-11-30). Thus two rules apply to a tool with such a plan:
  - The command `tools` reports the allowance of each model, from the public model list of the plan. The board counts the cost of a model for its allowance: cost × 100 / allowance. A model with an allowance of 15 dollars thus costs about 7 times more than the same model with 100 dollars.
  - The maximum cost has no exception. When each good model costs more, the tool gets no work of that kind. With the real data of 2026-11-30, OpenCode does small builds only, with a cheap model.
- The command `usage` reports how much of the OpenCode plan is used. The usage service of the plan tells it for the last 5 hours, the week and the month. The service needs the key that OpenCode is signed in with. The session script takes the key from OpenCode and sends it only to this service (owner, 2026-11-30).
- When the usage service gives no answer, the session script counts the use (owner, 2026-11-30): it takes the tokens of each model from the records of OpenCode on the agent host, counts them at the public prices of the plan, and divides by the allowance of the model. The count is for the week and for the last 30 days. It does not see the use of the plan on another computer, and it does not count a price that is higher at some hours. On 2026-11-30 the count gave 1 percent of the month and the service gave 47 percent, so the count is only a second source.
- A tool with no model that reaches the minimum gets no work of that kind. Thus a free model does not review.
- The board looks for a model in the data by its name. When the data has more than one version of a model, the board uses the newest one. A model that the board cannot find in the data has no score. The board does not choose it. The Settings page lists these models.
- With no key or no data, each tool runs its default model, as today. The default model of OpenCode is a small one, so it then does small builds only. The same applies when the model list of the OpenCode plan does not arrive: the command `tools` then reports no model for OpenCode. When a read fails, the board keeps the data of the last read, opens an alert and tries again each day.
- A review uses another tool than the build, as today.

Options that we did not take:

- **A list of models in the code or in a settings file.** A person must then change it for each new model. That is the problem of today.
- **An even spread of the work across the tools, with no look at the cost.** This was the first decision. The most expensive model then did as much work as a model with a similar score at a small part of the cost.
- **The cheapest model for each tool, and the cheapest tool first.** This was the second decision. With the real data, one tool then got almost all work, the plans of the other tools stayed unused, and a small plan got the most work. A lower score also came with the lower cost. The cost is a measure and not a bill, so the owner prefers a better model of middle cost.
- **A maximum cost in dollars for each task.** The board does not know the cost of a task before the task ends. To stop a task at a maximum loses the cost that the task has already caused. A fixed maximum also makes work wait when only an expensive tool is below its usage ceiling. The sizes and the maximum cost of each kind of work keep the cost down and make no work wait.
- **Only a hard maximum cost for a plan with allowances, with no count for the allowance.** With the real data, OpenCode then ran a model with an allowance of 15 dollars for small builds. That model uses about 4 times more of the plan than the model with 100 dollars.
- **Only the count of the use, with no read of the usage service.** This was the first decision, because the session script must read the key of the user for the service. The count saw only the use on the agent host and was much too low. The owner allowed the use of the key.
- **A stronger effort for a second review of the same item.** It is possible later. We do not know yet that it is necessary.

### Stage 3: the board keeps the tools updated

- Each of the four tools has an update command. Some tools also update themselves.
- One time each day, the board starts the update command of each installed tool that has no session on the screen. It updates one tool in each run of its timer. The session script gets the command `update` for this.
- The board updates no tool while the autopilot of each project is off.
- The board keeps the result of each update: no new version, the old and the new version, or the cause of a failure. The Departments page shows the last result with the tools.
- The agent user must be able to update the tool. A tool that the administrator installed for all users does not update. The board then shows the failure each day.
- When a tool cannot start after an update, the existing rules apply: the board uses the other tools and opens an alert. An alert is a row on the Alerts page and one notice through ntfy. It is not a work item and not a pull request (owner, 2026-11-29). The way back is the old version in the result and the install command of the tool.

## Packages and owners

Only the board package and `gemba/agents/agent_host` change. The owner is the workspace owner.

## Compatibility

No row of [docs/compatibility.md](../compatibility.md) changes. An older session script has no command `tools`. The board then uses the three tools and their default models, as today.

Before stage 2 works, the person who installs the board makes a free account at Artificial Analysis and gives the key to the board. The page that shows the scores must show a link to Artificial Analysis as the source of the data.

## Rollback

Each stage adds a table or columns and changes none. The previous release ignores them. To stop stage 2 without a rollback, remove the key: each tool then runs its default model.

## Acceptance checks

- Stage 1: with a stand-in report, the board gives no session to a tool that is not signed in, and the Departments page shows each tool. The command `tools` runs on a real agent host.
- Stage 2: with a stand-in data file, each tool gets its best model between the two lines of the work, and a model with no score is not chosen. A plan that tells the size small gives the build a small model. The tool that used the smallest part of its plan gets the work first. A tool whose plan gives allowances runs no model above the maximum cost. Real names of the four tools match the real data.
- Stage 3: with a stand-in tool, the board updates each tool that has no session, one in each run, and keeps the result. With the autopilot off, it updates no tool. The command `update` runs on a real agent host.
- After each stage: one run with real agents on the test repository.
