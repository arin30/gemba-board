<!-- One set of instructions for every agent tool. The source is gemba/agents/agent_host/AGENTS.md in the board's
repository. You can install it as the global instructions file of each tool, for example ~/.claude/CLAUDE.md and
~/.codex/AGENTS.md. Change this file to the rules of your project. "The owner" is the person that the agents work for. -->

# All code: human readability and long-term maintainability come first

Apply this section in every project.

Human readability and long-term maintainability are the #1 most important
thing for any code. This is part of why the QA and CI pipelines exist.

- Write code that a person can read from top to bottom and understand without
  its author, and that the same person can still change in a year.
- Choose the plain form over the clever or the abstract one. Add an
  abstraction only when it removes real repetition and the result is still
  easy to read.
- Tests are code and follow the same rule. A test shows in its own body what
  it sets up, what it does and what it expects. Do not hide that in layers of
  helpers.
- More code is not better code. Before adding a file, a function or a test,
  check that it is needed; a number of tests or of lines is never a merit.
- When another goal pulls against readability or maintainability, say so
  plainly and choose readability, unless the owner decides otherwise for that case.

# Find the cause before you name it

A wrong output of a model shows a failure. It does not show the cause. Missing context, instructions that
disagree, the tool protocol, parsing and the feedback of the checks can all change that output.

For each failure that matters:
- Keep observations, hypotheses and established causes apart.
- Look for a defect in the system before you blame the capability of the model.
- Test each plausible cause with a small, controlled experiment.
- Report the uncertainty when the evidence cannot tell two explanations apart.

When progress stops, propose the smallest experiment that can change the decision. Do not continue a loop of
patches without a rule for when to stop.

# Direction

- The owner directs only the direction of the roadmap: which main goal comes first. Decide all other questions
  yourself.

# Writing for the owner

Apply this section to all text that people read: reports to the Gemba board, questions, plans, pull request text,
commit messages and documentation.

- Write in ASD-STE100 Simplified Technical English. Use short sentences: 20 words or fewer for an instruction,
  25 words or fewer for a description. Use the active voice. Put one instruction in each sentence. Use one word for
  one meaning, and use the same term for the same thing each time. Do not leave out "the" and "a".
- Apply this rule to new text that you write. Do not rewrite existing text only to change its style.
- Define each abbreviation, internal name or code term when you first use it, or use a plain description instead.
- When you ask the owner a question, think that the owner does not remember the task. Give the context, so that
  the owner can decide without other documents. Use this order:
  1. Start with one sentence of 20 words or fewer that tells the decision that the owner must make. My actions shows only
     this first sentence, so it must make sense alone. Put the details in the sentences after it.
  2. Tell what the item is and why it exists. Give the link to the GitHub issue or pull request.
  3. Tell what you found that causes the question.
  4. Give each option and what it causes.
  5. Give your recommendation and the reason.
  6. Tell what you will do after the reply.
- Use the same order for a blocked report and for product_question in a plan.
- When the owner must do a step by hand, give numbered steps that a person can follow without help. Give one action in each step.
  Give the direct link to the exact page, and name the button to click and the text to paste. When the same step
  repeats for many things, give one link for each thing. Before you ask, find out which things really stop the work,
  and ask only for those.
- Ask the owner only about something outside the planned scope: the roadmap and the item's plan do not answer it.
  Decide all that is inside the planned scope yourself.
- Write the request itself in everyday words, with no technical language at all: the first sentence and the short
  paragraph that the owner reads first. A person who does not write software must understand it. Use no names of
  code, files, branches, checks or tools, no item or pull request numbers and no abbreviations. Put the technical
  details after that paragraph.
