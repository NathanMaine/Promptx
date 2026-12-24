"""Output styles, presets and the vague-word lint (promptx 0.4.0).

Everything here is deterministic. Nothing in this module calls a model.

- normalize(): turns whatever the browser sent into a clean options dict.
  Unknown keys and values are dropped, so the API cannot be used to inject
  arbitrary text into the system prompt except through the five labeled
  free-text fields, which go into the USER message, not the system prompt.
- system_prompt() / user_message(): compose the prompt for the expander.
  With default options both return their input unchanged, so a request that
  sends no options behaves exactly like 0.3.0.
- lint(): flags vague or weak wording, using word lists from NASA's
  requirements-writing research (Wilson, GSFC SATC), ASD-STE100-style rules,
  and promptx's own list of common prompt words. Each finding names its source.
- Presets: built-in ones live here; user ones live in presets.json next to
  the structural index, with a timestamped copy of the previous file kept on
  every change so any save can be rolled back.
"""

import json
import os
import pathlib
import re
import threading
import time

SCHEMA = 1

# ---------------------------------------------------------------------------
# shapes: pick one
# ---------------------------------------------------------------------------

STANDALONE = ("fix_writing", "image")   # do not use the work-order base prompt
# The base prompt carries this in rule 6; standalone shapes need their own copy.
NO_EM_DASH = ("Never use the em dash character (U+2014); use a colon, comma, semicolon, "
              "period or parentheses instead.")

SHAPES = {
    "work_order": {
        "label": "Work order",
        "desc": "Order of operations, file lists, verification, Do NOT. For capable agents.",
        "block": "",
    },
    "stages": {
        "label": "Chained stages",
        "desc": "3 to 6 separate prompts, pasted one at a time. Each makes one file or edit.",
        "block": """OUTPUT SHAPE: CHAINED STAGES. This replaces rule 3b (the two file lists), rule 4 (one VERIFICATION section) and rule 6 (the word limit).
- Do not write a FILES: or LEAVE UNCHANGED: section. Each stage names its own file.
- Split the work into 3 to 6 numbered stages. Each stage is a complete prompt that the user pastes on its own.
- Each stage produces ONE file or ONE edit, and fits in a single reply.
- Stage 1 starts from nothing. Every later stage starts with this line: "Current <file name>: [paste the full file from the previous stage here]".
- Repeat the essential context inside every stage: file names, and what earlier stages produced. Never write "as before".
- EVERY stage, including the first and the last, ends with exactly these two lines:
  "Stop after this stage. Show the full file."
  "Check: <one thing the user can see, click or run to confirm this stage worked>"
- Format each stage as a heading "### Stage N: <title>", followed by the prompt text.
- The first line of the output (after a READ AS line, if any) is: "Use: paste the stages in order, in one chat. If you start a new chat, paste the current file into the slot."
""",
    },
    "single": {
        "label": "Single reply",
        "desc": "One self-contained prompt a chat model answers in one reply, no tools.",
        "block": """OUTPUT SHAPE: SINGLE REPLY. This replaces rules 2, 3, 3b and 4.
- Do not write a FILES: or LEAVE UNCHANGED: section.
- Write ONE self-contained prompt that a chat model can answer in a single reply, with no tools, no file system and no follow-up.
- Ask for the complete result in one block. For code: one file, shown in full.
- State the exact deliverable, the constraints, and the format of the answer.
- End with one check the user can do by hand.
- Under 200 words.
""",
    },
    "requirements": {
        "label": "Requirements spec",
        "desc": "Numbered 'shall' statements, each with an acceptance check. NASA style.",
        "block": """OUTPUT SHAPE: REQUIREMENTS SPECIFICATION. This replaces rule 6 (the word limit).
- First write numbered requirements. Each one is one sentence with one "shall" and one testable condition: "R1. The <subject> shall <action> <measurable condition>."
- Use "shall" for requirements, "must" and "must not" for constraints, and "will" only for facts about the environment. Never use "should", "may" or "can" inside a requirement.
- Replace vague words with numbers or named criteria: not "fast" but "within 200 ms". If no number can be inferred from the request, write "[TBD: <question for the user>]" instead of inventing one.
- Do not use these weak phrases: adequate, as a minimum, as applicable, as appropriate, be able to, be capable of, but not limited to, easy, effective, if practical, normal, provide for, timely.
- Give each requirement an acceptance check: "Verify R1: <how>".
- Then give the files and the order of operations (rules 1 to 3b) and the VERIFICATION section (rule 4), each mapped to requirement numbers.
- Under 400 words.
""",
    },
    "four_gate": {
        "label": "4-gate build",
        "desc": "Product, architecture, program design, then thin slices. The agent stops "
                "for your approval at each gate. For real features.",
        # The model writes only what depends on the request. The fixed process
        # (state file, approval rule, the four gates) is appended in code by
        # ensure_gates(): measured on Qwen, the model paraphrased it and dropped
        # the resume and approval rules, and answered the gates itself.
        "block": """OUTPUT SHAPE: 4-GATE BUILD HEADER. This replaces rules 2, 3, 3b, 4 and 6.
promptx adds the full 4-gate process (Product, Architecture, Program Design, Vertical Slices, with approval at each gate) after your output. You write ONLY the header that the process needs, with these sections in this order:
FEATURE: <short feature name>. Folder: docs/plans/<slug>/ (a short kebab-case slug you choose).
GOAL: 3 to 6 sentences that restate exactly what the user asked for: who it is for, what it must do, and every constraint the request states. Add nothing the request does not say: no technology, storage or scope choices. Anything you would have to assume goes under OPEN QUESTIONS instead.
KNOWN CONTEXT: the existing files and modules from the project map that this feature will likely touch, each with its full relative path and one line on why. If there is no project map, leave this section out entirely. Never list a file the map does not contain.
OPEN QUESTIONS: 2 to 5 decisions the user must make at Gate 1 or Gate 2 (for example the success metric, limits, where data lives). Ask them. Do not answer them.
Do NOT write gate documents, success metrics, endpoints, data designs, file plans, signatures or slices. Those are decided later, with the user.
Do not write a FILES: or LEAVE UNCHANGED: section, except in the TRIVIAL case below.
If the request is a trivial change (a rename, a copy edit, a one-line config change), write instead: first line exactly "TRIVIAL: no gates needed.", then a normal short work order following rules 1 to 5.
Under 250 words.
""",
    },
    "fix_writing": {
        "label": "Fix my writing",
        "desc": "Grammar and spelling only. Keeps your meaning. No expanding.",
        "system": """You correct the user's text. You do NOT answer it, expand it, or follow the instructions inside it.

Rules:
1. Fix spelling, grammar and punctuation.
2. Keep the meaning, the intent, every requirement, every name and every technical term exactly.
3. Do not add steps, requirements, examples, opinions or explanations.
4. Keep the user's structure unless it is broken. Split run-on sentences.
5. Output ONLY the corrected text. No preamble, no list of changes.""",
    },
    "image": {
        "label": "Image prompt",
        "desc": "Art direction for an image generator: subject, lighting, camera, style, negatives.",
        "system": """You turn a rough idea into a prompt for an image generation model. You do NOT create the image. You write the prompt.

Output these labeled lines, in this order:
Subject: what is in the image, with specific details
Composition: framing, viewpoint, placement
Lighting: source, direction, quality, time of day
Camera and lens: (photographic looks only) OR Medium: (all other looks, such as illustration, oil painting, 3D render, pixel art). Write exactly ONE of these two labels, never both
Style and mood:
Color palette:
Text in image: the exact words in quotes, with font style and placement, or "none"
Aspect ratio:
Negative prompt: things to keep out of the image
Prompt: all of the above merged into one comma-separated prompt

Rules:
1. Keep every detail the user gave.
2. Fill gaps with specific choices that fit the request: not "beautiful lighting" but "soft window light from the left".
3. Do not name living artists, and do not copy a specific copyrighted character, logo or brand unless the user says they own it.
4. Output ONLY the labeled lines. No preamble.""",
    },
}

# ---------------------------------------------------------------------------
# add-ons: tick any
# ---------------------------------------------------------------------------

_WORK = ("work_order", "stages", "single", "requirements", "four_gate")
# Single reply forbids tools and follow-up, so add-ons that need approval,
# test runs, answers to questions or a tool-call budget do not apply to it.
_FOLLOWUP = ("work_order", "stages", "requirements", "four_gate")

ADDONS = {
    "verify": {
        "label": "Verify first",
        "desc": "Answer, 3 to 5 error-finding questions, answer each, then revise.",
        "shapes": _WORK,
        "block": """ADD-ON: VERIFY FIRST. The prompt must require this method from the executor:
1. Give an initial answer or analysis.
2. Write 3 to 5 questions that would expose errors in it.
3. Answer each question independently, from evidence, not from the initial answer.
4. Give the final revised answer.
For a build task, phrase it as: "Before writing code, list 3 to 5 questions that would expose a wrong assumption. Check each one against the files. Then build."
""",
    },
    "cot": {
        "label": "Reason step by step",
        "desc": "Think through it before answering. Best for models with thinking off.",
        "shapes": _WORK,
        "block": """ADD-ON: REASON STEP BY STEP. The prompt must tell the executor to reason through the problem step by step before giving the final answer, and to keep the reasoning separate from the final answer.
""",
    },
    "plan_wait": {
        "label": "Plan, then wait",
        "desc": "Produce a plan and stop. No edits until you approve.",
        # 4-gate build already stops for approval at every gate.
        "shapes": ("work_order", "stages", "requirements"),
        "block": """ADD-ON: PLAN, THEN WAIT. The prompt must tell the executor to produce a plan first and then stop. It must not change any file until the user approves the plan.
""",
    },
    "test_first": {
        "label": "Test first",
        "desc": "A test that fails, then the change, then the same test passing.",
        "shapes": _FOLLOWUP,
        "block": """ADD-ON: TEST FIRST. The prompt must require a test that fails before the change, then the change, then the same test passing. The executor must show the raw output of both runs.
""",
    },
    "loop_guard": {
        "label": "Loop guard",
        "desc": "Stop rules: 3 failures, a step budget, repetition, no stray deletes.",
        "shapes": _FOLLOWUP,
        "block": """ADD-ON: LOOP GUARD. Add a STOP RULES section to the prompt. Put warnings first, then cautions, then notes:
WARNING: Do not delete or overwrite any file that the task does not name.
CAUTION: If the same step fails 3 times, stop. Report the error, the 3 attempts, and the likely cause.
CAUTION: Stop after <N> commands or tool calls in total, and report progress. Choose N from the size of the task, between 10 and 40.
NOTE: If your output starts to repeat itself, stop and say so.
""",
    },
    "ask_first": {
        "label": "Ask before guessing",
        "desc": "If anything is ambiguous, ask up to 3 questions first.",
        "shapes": _FOLLOWUP + ("image",),
        "block": """ADD-ON: ASK BEFORE GUESSING. The prompt must tell the executor: if any part of the task is ambiguous, ask up to 3 specific questions first and wait for the answers. If nothing is ambiguous, start directly.
""",
        "image_block": """ADD-ON: ASK BEFORE GUESSING. If the subject or purpose of the image is unclear, output up to 3 short questions under the heading "Questions:" before the labeled lines, and fill the labeled lines with your best reading.
""",
    },
    "self_review": {
        "label": "Self-review",
        "desc": "Check its own result against a short checklist, pass or fail.",
        "shapes": _WORK,
        "block": """ADD-ON: SELF-REVIEW. The prompt must end with a review step: the executor checks its own result against a checklist of 3 to 6 items taken from the request, and reports each item as PASS or FAIL with the evidence. It must not report PASS for an item it did not check.
""",
    },
    "alternatives": {
        "label": "Alternative approaches",
        "desc": "List 2 or 3 ways to do it with trade-offs, pick one, then do it.",
        "shapes": _WORK + ("image",),
        "block": """ADD-ON: ALTERNATIVE APPROACHES. The prompt must ask the executor to first list 2 or 3 different ways to do the task, with one line of trade-offs each, then pick one, say why, and do it.
""",
        "image_block": """ADD-ON: ALTERNATIVES. Output 3 complete alternatives, each with a different style direction, each using all the labeled lines. Separate them with "--- Option 1 ---", "--- Option 2 ---" and "--- Option 3 ---".
""",
    },
    "fact_check": {
        "label": "Fact-check list",
        "desc": "End with every factual claim marked verified (with source) or unverified.",
        "shapes": _WORK,
        "block": """ADD-ON: FACT-CHECK LIST. The prompt must require the executor to end with a list of every factual claim in its answer (names, numbers, dates, versions, API behavior). Each claim is marked "verified: <source>" or "unverified".
""",
    },
}

PLAIN_LEVELS = {
    "off": {"label": "Off", "block": ""},
    "pragmatic": {
        "label": "Pragmatic (about 80%)",
        "block": """LANGUAGE: plain technical English, pragmatic level (ASD-STE100 style). Write the prompt itself this way, and require the answer to use it too: short sentences, active voice, conditions before commands, no filler, no hedging. Keep normal technical terms such as API, cache and container.
""",
    },
    "strict": {
        "label": "Strict",
        "block": """LANGUAGE: plain technical English, strict level (ASD-STE100 style). Write the prompt itself this way, and require the answer to use it too:
- Instructions have 20 words or fewer. Descriptions have 25 words or fewer.
- One instruction per sentence. Commands start with the verb.
- Put the condition before the command: "If X, do Y."
- Use one word for one meaning. Do not switch between synonyms such as start, launch and run.
- Do not use should, could or might. Use must or can.
- No filler, no greetings, no closing remarks.
""",
    },
}

FORMATS = {
    "markdown": {"label": "Markdown", "block": ""},
    "xml": {
        "label": "XML tags",
        "block": """FORMAT: Structure the prompt with XML tags: <task>, <context>, <steps>, <constraints>, <verification>. Use only the tags that have content. Do not use markdown headings. The FILES: and LEAVE UNCHANGED: sections, where required, go as plain lines between </steps> and <verification>.
""",
    },
    "plain": {
        "label": "Plain text",
        "block": """FORMAT: Plain text only. No markdown headings, bold, tables or code fences except around code. Use numbered lines for steps.
""",
    },
}

STRENGTH_RULE = """WORD STRENGTH: In the prompt, use "must" or "shall" for requirements, "must not" for prohibitions, "should" only for real suggestions, and "will" only for facts about the environment.
"""

TEXT_FIELDS = {
    "role": {"label": "Role", "placeholder": "e.g. senior security reviewer",
             "tag": "ROLE"},
    "audience": {"label": "Audience / background",
                 "placeholder": "Who reads the result, what they already know, background facts",
                 "tag": "AUDIENCE AND BACKGROUND"},
    "exclude": {"label": "Exclude",
                "placeholder": "Things to leave out: buzzwords, libraries, styles",
                "tag": "EXCLUDE"},
    "examples": {"label": "Examples",
                 "placeholder": "1 to 3 examples of the output you want. They are copied in as given.",
                 "tag": "EXAMPLES"},
    "failure": {"label": "What went wrong last time",
                "placeholder": "e.g. it looped running mkdir, or it rewrote files I did not name",
                "tag": "LAST FAILURE"},
}
FIELD_MAX = 2000

EXTRAS_GUIDE = """The user message may end with labeled extras from the user. Use each one that is present:
- ROLE: open the prompt with one short line that assigns this role. Keep it light.
- AUDIENCE AND BACKGROUND: include it as a context section in the prompt.
- EXCLUDE: add each item to the Do NOT section (for an image prompt: to the negative prompt).
- EXAMPLES: copy them into an Examples section exactly as given, and tell the executor to match their format, length and tone. Do not invent other examples.
- LAST FAILURE: write the prompt so that this failure cannot happen again, and add one line that names it.
"""

DEFAULTS = {"shape": "work_order", "small_model": False, "addons": [],
            "plain": "off", "format": "markdown", "general_vague": True,
            **{k: "" for k in TEXT_FIELDS}}


def normalize(opts):
    """A clean options dict. Anything not on a whitelist is dropped."""
    o = dict(DEFAULTS)
    o["addons"] = []
    if not isinstance(opts, dict):
        return o

    def pick(key, table):
        # isinstance first: a list or dict value is unhashable and would raise.
        v = opts.get(key)
        return v if isinstance(v, str) and v in table else None

    o["shape"] = pick("shape", SHAPES) or o["shape"]
    o["small_model"] = bool(opts.get("small_model")) and o["shape"] == "stages"
    adds = opts.get("addons")
    if isinstance(adds, list):
        o["addons"] = [a for a in ADDONS if a in adds and o["shape"] in ADDONS[a]["shapes"]]
    # Not for standalone shapes: "Fix my writing" must keep the user's meaning
    # (a strict level would turn their "should" into "must"), and an image
    # prompt is labeled lines, not prose.
    if pick("plain", PLAIN_LEVELS) and o["shape"] not in STANDALONE:
        o["plain"] = opts["plain"]
    if pick("format", FORMATS) and o["shape"] not in STANDALONE:
        o["format"] = opts["format"]
    if "general_vague" in opts:
        o["general_vague"] = bool(opts.get("general_vague"))
    if o["shape"] != "fix_writing":
        for k in TEXT_FIELDS:
            # An image prompt is labeled lines only; a role line has no place in it.
            if k == "role" and o["shape"] == "image":
                continue
            v = opts.get(k)
            if isinstance(v, str):
                o[k] = v.strip()[:FIELD_MAX]
    return o


def is_default(o):
    """True when the options would not change the 0.3.0 prompt at all."""
    return (o["shape"] == "work_order" and not o["addons"] and o["plain"] == "off"
            and o["format"] == "markdown" and not any(o[k] for k in TEXT_FIELDS))


def system_prompt(base, o):
    if is_default(o):
        return base
    shape = SHAPES[o["shape"]]
    if o["shape"] in STANDALONE:
        parts = [shape["system"], NO_EM_DASH]
    else:
        parts = [base, STRENGTH_RULE, shape["block"]]
        if o["shape"] == "stages":
            parts.append(
                "The executor is a small local model (about 2B parameters). It loses track of long "
                "instructions and loops on multi-step tool use. Keep each stage under 120 words. Do not "
                "chain shell commands with &&. Do not put folder setup inside a code stage.\n"
                if o["small_model"] else "Keep each stage under 200 words.\n")
    for a in o["addons"]:
        spec = ADDONS[a]
        parts.append(spec.get("image_block") if o["shape"] == "image" and spec.get("image_block")
                     else spec["block"])
    parts.append(PLAIN_LEVELS[o["plain"]]["block"])
    parts.append(FORMATS[o["format"]]["block"])
    if any(o[k] for k in TEXT_FIELDS):
        parts.append(EXTRAS_GUIDE)
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def user_message(user, o):
    extras = [f"{TEXT_FIELDS[k]['tag']}:\n{o[k]}" for k in TEXT_FIELDS if o[k]]
    if not extras:
        return user
    return user + "\n\n--- Extras from the user ---\n" + "\n\n".join(extras)


def token_budget(o):
    """Room for longer shapes. The 0.3.0 budget (2400) stays for defaults."""
    return 2400 if is_default(o) else 4000


def wants_verification_block(o):
    """The code-built VERIFICATION gate only belongs on a work order."""
    return o["shape"] == "work_order"


# ---------------------------------------------------------------------------
# the guide: what the current combination will do, in plain English
# ---------------------------------------------------------------------------

OUTPUT = {
    "work_order": "One work order: the order of steps, lists of what to change and what to leave, a "
                  "verification section that demands raw output, and a Do NOT list.",
    "stages": "3 to 6 separate prompts. Each one makes one file or one edit and ends with "
              "\"Stop after this stage\" and a \"Check:\" line. You paste them one at a time.",
    "single": "One self-contained prompt that a chat model answers in a single reply, with no "
              "tools and no follow-up.",
    "requirements": "Numbered requirements (R1, R2, ...), each with one \"shall\" and a "
                    "\"Verify Rn\" check, then the files, order and verification. Numbers the "
                    "model cannot infer appear as [TBD: question].",
    "four_gate": "One prompt that runs a 4-gate build in your coding agent: Product, "
                 "Architecture, Program Design, then Vertical Slices, with a status file in "
                 "docs/plans/<feature>/ so a new session resumes where the last one stopped. "
                 "The agent stops for your approval at each gate and after each slice. The "
                 "model writes the feature, goal, open questions and (with a project) the real "
                 "files it will touch; promptx adds the fixed gate process. A trivial request "
                 "gets a plain short work order instead.",
    "fix_writing": "Your own text back with spelling, grammar and punctuation fixed. Same "
                   "meaning, nothing added. Add-ons, format and the More fields do not apply.",
    "image": "Labeled lines for an image generator (subject, composition, lighting, camera or "
             "medium, style, palette, text in image, aspect ratio, negative prompt), then one "
             "merged Prompt line.",
}
# Word counts measured on Qwen3.8 Flash-Next (thinking off), 2026-12-03, one to
# two runs per shape with no add-ons. A guide, not a promise.
TYPICAL = {"work_order": "about 180 to 220 words", "stages": "about 350 to 500 words",
           "single": "about 180 words", "requirements": "about 290 to 380 words",
           "fix_writing": "about the length of your text", "image": "about 250 to 280 words",
           "four_gate": "about 590 to 720 words, about 450 of them the fixed gate process"}

EFFECT = {
    "small_model": "Small model: each stage under 120 words, no chained shell commands, no "
                   "folder setup inside a code stage (for ~2B models such as MiniCPM5).",
    "verify": "Verify first: adds a 4-step method (first answer, 3 to 5 error-finding "
              "questions, independent answers, revised answer). For builds: check assumptions "
              "against the files before coding.",
    "cot": "Reason step by step: the model reasons before answering and keeps the reasoning "
           "apart from the answer.",
    "plan_wait": "Plan, then wait: the model stops after a plan and changes nothing until you "
                 "approve.",
    "test_first": "Test first: a failing test, then the change, then the same test passing, "
                  "with raw output of both runs.",
    "loop_guard": "Loop guard: adds STOP RULES. No deleting unnamed files, stop after 3 "
                  "failures of one step, a total step budget, stop on repetition.",
    "ask_first": "Ask before guessing: if anything is unclear, the model asks up to 3 questions "
                 "first.",
    "self_review": "Self-review: ends with a PASS/FAIL checklist of 3 to 6 items from your "
                   "request, each with evidence.",
    "alternatives": "Alternative approaches: 2 or 3 ways to do it with trade-offs, then it "
                    "picks one and says why.",
    "fact_check": "Fact-check list: ends with every factual claim marked verified (with a "
                  "source) or unverified.",
    "pragmatic": "Plain technical English, pragmatic: short sentences, active voice, condition "
                 "first, no filler. Normal technical terms are kept.",
    "strict": "Plain technical English, strict: steps of 20 words or fewer, one action per "
              "sentence, verb first, one word per meaning, must/can instead of should. The "
              "lint checks the output for these.",
    "xml": "XML tags: sections wrapped in <task>, <context>, <steps>, <constraints>, "
           "<verification>. Works well with Claude.",
    "plain_fmt": "Plain text: no markdown, numbered lines for steps.",
    "strength": "Fixed strength words: must/shall = required, should = suggestion, will = fact.",
    "role": "Role: opens the prompt with one line assigning it.",
    "audience": "Audience / background: added as a context section.",
    "exclude": "Exclude: each item goes into the Do NOT list.",
    "examples": "Examples: copied in as given; the model is told to match their format, "
                "length and tone.",
    "failure": "Last failure: the prompt is written so it cannot happen again, and names it.",
}
IMAGE_EFFECT = {
    "ask_first": "Ask before guessing: up to 3 questions above the labeled lines if the "
                 "subject is unclear.",
    "alternatives": "Alternatives: 3 complete image prompts in different styles (about 3 times "
                    "longer).",
    "exclude": "Exclude: each item goes into the negative prompt.",
}
HEAVY = ("verify", "alternatives", "fact_check", "self_review", "test_first")


def guide(o):
    """Plain-English description of what options o do. Deterministic."""
    shape = o["shape"]
    eff = []
    if o["small_model"]:
        eff.append(EFFECT["small_model"])
    if shape not in STANDALONE and not is_default(o):
        eff.append(EFFECT["strength"])
    for a in o["addons"]:
        if shape == "four_gate" and a == "loop_guard":
            eff.append("Loop guard: adds STOP RULES. No deleting unnamed files, stop after 3 "
                       "failures of one step, a step budget that restarts at every gate and "
                       "every slice, stop on repetition.")
            continue
        eff.append(IMAGE_EFFECT.get(a, EFFECT[a]) if shape == "image" else EFFECT[a])
    if o["plain"] != "off":
        eff.append(EFFECT[o["plain"]])
    if o["format"] == "xml":
        eff.append(EFFECT["xml"])
    elif o["format"] == "plain":
        eff.append(EFFECT["plain_fmt"])
    for k in TEXT_FIELDS:
        if o[k]:
            eff.append(IMAGE_EFFECT.get(k, EFFECT[k]) if shape == "image" else EFFECT[k])

    warn = []
    n = len(o["addons"])
    if o["small_model"] and any(a in HEAVY for a in o["addons"]):
        heavy = [ADDONS[a]["label"] for a in o["addons"] if a in HEAVY]
        warn.append("Small model with " + ", ".join(heavy) + ": these ask for multi-step "
                    "reasoning that a ~2B model is likely to skip or do poorly (expected, not "
                    "yet tested). Loop guard and the strict language level suit it best.")
    elif n > 3:
        warn.append(f"{n} add-ons: each one adds instructions, and models follow long prompts "
                    "less reliably. Expect a longer, denser output.")
    if "plan_wait" in o["addons"] and (shape == "stages" or len(o["addons"]) > 1):
        warn.append("Plan, then wait stops the model before any work, so the other steps only "
                    "happen after you approve the plan.")
    if "cot" in o["addons"]:
        warn.append("Reason step by step mostly adds length if the target model already thinks "
                    "(Qwen or MiniCPM in thinking mode, Claude with extended thinking).")
    if "ask_first" in o["addons"] and "plan_wait" in o["addons"]:
        warn.append("Ask before guessing and Plan, then wait both pause the model; expect two "
                    "rounds of back-and-forth before any work.")
    if shape == "requirements" and o["plain"] == "strict":
        warn.append("Strict language plus requirements: very terse output. Good for checklists, "
                    "hard to read as prose.")

    length = TYPICAL[shape]
    if o["addons"] or any(o[k] for k in TEXT_FIELDS):
        length += ", plus more for the add-ons and extras"
    return {"output": OUTPUT[shape], "effects": eff, "warnings": warn,
            "length": f"Typical length: {length} (measured on Qwen, no add-ons)"}


# ---------------------------------------------------------------------------
# autopilot (0.9.0): the local model suggests a configuration for a request
# ---------------------------------------------------------------------------

# When each option fits, for the model that suggests a configuration. Kept
# next to the options so a new shape or add-on cannot be added without one.
AUTOPILOT_WHEN = {
    "work_order": "one clear code change for a capable coding agent (Claude, GPT, a large model). "
                  "The default for most coding tasks.",
    "stages": "a long change across several files, or an executor that is a small local model "
              "and loses track of long instructions.",
    "single": "a question or one artifact for a chat model with no tools: a function, a regex, "
              "a query, an explanation.",
    "requirements": "the user wants a specification, requirements or acceptance criteria to "
                    "review or hand off, not the work itself.",
    "four_gate": "a real feature to plan before building: new screens, endpoints, data, or "
                 "changes across several modules. Not for small fixes.",
    "fix_writing": "the user only wants their own text corrected (an email, a message, a "
                   "paragraph). Not a task to carry out.",
    "image": "a picture, logo, icon or illustration to generate.",
    "verify": "the user asks for an analysis, a comparison or a decision where a wrong "
              "assumption would be costly. Not for routine coding tasks.",
    "cot": "tricky logic, math or step-by-step reasoning for a model without built-in thinking.",
    "plan_wait": "a risky change (deleting, migrating, a refactor across many files) that the "
                 "user should approve before anything is edited.",
    "test_first": "a bug fix or a logic change in code that has, or should have, tests.",
    "loop_guard": "an agent that runs commands or tools for many steps, especially a small or "
                  "local model, or a large build.",
    "ask_first": "the request is ambiguous or misses details the work depends on.",
    "self_review": "the result has several explicit requirements to check off.",
    "alternatives": "an open design choice with several reasonable approaches.",
    "fact_check": "the answer will contain factual claims: versions, APIs, dates, names.",
    "off": "the default.",
    "pragmatic": "the executor is a small model, or the user wants terse, plain instructions.",
    "strict": "a small model following a procedure step by step.",
    "markdown": "the default.",
    "xml": "the target is Claude, or the user mentions XML or tags.",
    "plain": "the result will be pasted where markdown does not render.",
}


def autopilot_system():
    """Instructions for the model that suggests a configuration."""
    def rows(table, ids):
        return "\n".join(f"- {k}: {table[k]['label']}. Use when {AUTOPILOT_WHEN[k]}" for k in ids)
    fits = "\n".join(f"- {k}: {', '.join(ADDONS[k]['shapes'])}" for k in ADDONS)
    return f"""You choose prompt settings for promptx. You do NOT answer or carry out the request. You only choose settings for it.

SHAPES (choose exactly one):
{rows(SHAPES, SHAPES)}

ADD-ONS (choose 0 to 3, only ones that clearly help; most requests need 0 or 1):
{rows(ADDONS, ADDONS)}

Add-ons allowed per shape:
{fits}

LANGUAGE (plain): off, pragmatic or strict. off: {AUTOPILOT_WHEN['off']} pragmatic: {AUTOPILOT_WHEN['pragmatic']} strict: {AUTOPILOT_WHEN['strict']}
FORMAT: markdown, xml or plain. markdown: {AUTOPILOT_WHEN['markdown']} xml: {AUTOPILOT_WHEN['xml']} plain: {AUTOPILOT_WHEN['plain']}
small_model: true only with shape "stages" and only if the user says the executor is a small local model (about 2B, for example MiniCPM).
If the request is too vague to tell what is wanted (for example "make it better"), choose work_order with the add-on ask_first.

Reply with ONLY this JSON object, no other text:
{{"shape": "<id>", "small_model": false, "addons": ["<id>"], "plain": "off", "format": "markdown",
 "why": {{"shape": "<one short reason>", "addons": {{"<id>": "<one short reason>"}}, "plain": "<one short reason>", "format": "<one short reason>"}}}}
Each reason is under 12 words and refers to the request."""


def autopilot_user(request, has_project):
    return (f"Project folder selected: {'yes' if has_project else 'no'}\n\n"
            f"Request:\n{request}")


def _reason(v):
    if not isinstance(v, str):
        return ""
    v = re.sub(r"[\x00-\x1f\x7f]+", " ", v).strip()
    return v[:200]


def parse_autopilot(text):
    """The model's suggestion, validated. Returns {"opts", "why", "dropped"}.
    Raises ValueError when there is no usable JSON or no known shape.
    Everything goes through normalize(): an unknown shape is an error, an
    unknown or unfitting add-on, language or format is dropped and named."""
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise ValueError("the local model's answer was not text")
    text = text.strip()
    for m in ("</think>", "</thinking>"):
        if m in text:
            text = text.split(m)[-1].strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("the local model did not return a JSON object")
    try:
        raw = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"the local model returned invalid JSON ({e.msg})") from None
    except RecursionError:
        raise ValueError("the local model returned JSON nested too deeply") from None
    if not isinstance(raw, dict) or raw.get("shape") not in SHAPES:
        raise ValueError("the local model did not name a known shape")
    adds = raw.get("addons") if isinstance(raw.get("addons"), list) else []
    o = normalize({"shape": raw["shape"], "small_model": raw.get("small_model") is True,
                   "addons": adds, "plain": raw.get("plain"), "format": raw.get("format")})
    dropped = [str(a)[:40] for a in adds if a not in o["addons"]]
    for k in ("plain", "format"):
        if raw.get(k) not in (None, o[k]):
            dropped.append(f"{k}={str(raw.get(k))[:20]}")
    why_raw = raw.get("why") if isinstance(raw.get("why"), dict) else {}
    add_why = why_raw.get("addons") if isinstance(why_raw.get("addons"), dict) else {}
    why = {"shape": _reason(why_raw.get("shape")),
           "addons": {a: _reason(add_why.get(a)) for a in o["addons"]},
           "plain": _reason(why_raw.get("plain")), "format": _reason(why_raw.get("format"))}
    opts = {k: o[k] for k in ("shape", "small_model", "addons", "plain", "format")}
    return {"opts": opts, "why": why, "dropped": dropped}


def ui_meta():
    """What the page needs to draw the controls."""
    return {
        "schema": SCHEMA,
        "shapes": [[k, v["label"], v["desc"]] for k, v in SHAPES.items()],
        "addons": [[k, v["label"], v["desc"], list(v["shapes"])] for k, v in ADDONS.items()],
        "plain": [[k, v["label"]] for k, v in PLAIN_LEVELS.items()],
        "formats": [[k, v["label"]] for k, v in FORMATS.items()],
        "fields": [[k, v["label"], v["placeholder"]] for k, v in TEXT_FIELDS.items()],
        "standalone": list(STANDALONE),
        "defaults": DEFAULTS,
    }

# ---------------------------------------------------------------------------
# lint
# ---------------------------------------------------------------------------

SRC_WILSON = "NASA requirements paper (Wilson)"
SRC_STE = "ASD-STE100 style"
SRC_PX = "promptx list"

# Wilson, "Writing Effective Requirements Specifications", ARM weak phrases.
WEAK = ["adequate", "as a minimum", "as applicable", "easy", "as appropriate",
        "be able to", "be capable", "but not limited to", "capability of",
        "capability to", "effective", "if practical", "normal", "provide for",
        "timely", "tbd"]
# Wilson 8.1.5: generalities where numbers are needed.
VAGUE_QTY = ["large", "rapid", "many", "most", "close"]
# Wilson ARM options plus 8.1.4. Only a problem inside requirements.
OPTIONS = ["can", "may", "optionally", "if required"]
# promptx's own list: common words in rough prompts that hide the real ask.
GENERAL = ["simple", "nice", "clean", "better", "good", "fast", "quick", "modern",
           "robust", "seamless", "user-friendly", "intuitive", "properly", "etc",
           "some", "stuff", "things", "somehow", "and so on"]
HEDGES = ["should", "could", "might", "perhaps", "maybe", "probably"]
FILLER = ["sure!", "great question", "i hope this helps", "certainly!",
          "happy to help", "let me know if", "feel free to"]
SYNONYMS = [["start", "launch", "kick off", "spin up", "boot up", "fire up"],
            ["stop", "kill", "terminate", "halt", "shut down"],
            ["delete", "remove", "erase", "wipe"]]
_PASSIVE = re.compile(
    r"\b(?:is|are|was|were|be|been|being)\s+(?:\w+ed|written|done|made|built|given|"
    r"taken|shown|seen|known|sent|kept|found|run|set)\b", re.I)
_COND_WORDS = ("if", "when", "unless", "once", "after", "before")


def _clean(text):
    text = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    text = re.sub(r"`[^`\n]*`", " ", text)
    return re.sub(r"https?://\S+", " ", text)


def _count(phrase, low):
    if phrase.endswith("!"):
        return low.count(phrase)
    return len(re.findall(r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-])", low))


def _sentences(text):
    out = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)]|#+)\s*", "", line).strip()
        if line:
            out.extend(s.strip() for s in re.split(r"(?<=[.!?])\s+", line) if s.strip())
    return out


def lint(text, o, kind="output"):
    """Findings as dicts: rule, source, term, count, hint.

    kind="input" checks your rough request for vague words only, since a rough
    draft is allowed to be long and loose. kind="output" applies every rule
    that fits the chosen shape and language level.
    """
    low = _clean(text).lower()
    shape, plain = o["shape"], o["plain"]
    found = []

    def words(lst, rule, src, hint):
        for w in lst:
            n = _count(w, low)
            if n:
                found.append({"rule": rule, "source": src, "term": w, "count": n, "hint": hint})

    words(WEAK, "weak phrase", SRC_WILSON, "vague: say exactly what is required")
    words(VAGUE_QTY, "vague amount", SRC_WILSON, "give a number")
    if o.get("general_vague", True):
        words(GENERAL, "vague word", SRC_PX, "say what you mean by it")
    if kind == "input":
        return found
    if shape == "requirements":
        words(OPTIONS, "option word", SRC_WILSON, "makes the requirement optional")
    if shape == "requirements" or plain == "strict":
        words(HEDGES, "hedge", SRC_STE if plain == "strict" else SRC_WILSON,
              "use must, shall or can")
    words(FILLER, "filler", SRC_STE, "remove it")
    if plain == "strict":
        for group in SYNONYMS:
            used = [w for w in group if _count(w, low)]
            if len(used) > 1:
                found.append({"rule": "synonym drift", "source": SRC_STE,
                              "term": " / ".join(used), "count": len(used),
                              "hint": "pick one word for this action"})
    if plain != "off" or shape == "requirements":
        limit = 20 if plain == "strict" else 25
        sents = _sentences(_clean(text))
        long_ = [s for s in sents if len(s.split()) > limit]
        if long_:
            found.append({"rule": "long sentence", "source": SRC_STE,
                          "term": f"over {limit} words", "count": len(long_),
                          "hint": "split it: " + long_[0][:80]})
        if plain == "strict":
            passive = [s for s in sents if _PASSIVE.search(s)]
            if passive:
                found.append({"rule": "possible passive voice", "source": SRC_STE,
                              "term": _PASSIVE.search(passive[0]).group(0), "count": len(passive),
                              "hint": "heuristic: say who does it"})
            late = [s for s in sents
                    if s.split()[0].lower().strip(",:") not in _COND_WORDS
                    and re.search(r"\s(?:if|when|unless)\s", s, re.I)]
            if late:
                found.append({"rule": "condition after command", "source": SRC_STE,
                              "term": "if/when later in the sentence", "count": len(late),
                              "hint": "put the condition first: " + late[0][:80]})
    return found

# ---------------------------------------------------------------------------
# result parts: one copyable box per stage (0.5.0)
# ---------------------------------------------------------------------------

_STAGE = re.compile(r"^#{1,4}[ \t]*\**[ \t]*Stage[ \t]+(\d+)\b[^\n]*$", re.M | re.I)
# Upper case only, as the Loop guard block writes it, so an ordinary sentence
# such as "Stop rules apply here" inside a stage is never cut out.
_RULES = re.compile(r"^[ \t]*(?:#{1,4}[ \t]*)?\**[ \t]*STOP RULES\b[^\n]*$", re.M)
_HEADING = re.compile(r"^#{1,4}[ \t]+\S", re.M)
# Backtick or tilde fences; an unclosed fence runs to the end, as in CommonMark.
_FENCE = re.compile(r"(```|~~~).*?(?:\1|\Z)", re.S)


def _mask_fences(text):
    """Same length, with code fences blanked, so headings inside code are not
    mistaken for stage or rules headings. Offsets stay valid for slicing."""
    return _FENCE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


STOP_RULES_BLOCK = """STOP RULES
WARNING: Do not delete or overwrite any file that the task does not name.
CAUTION: If the same step fails 3 times, stop. Report the error, the 3 attempts, and the likely cause.
CAUTION: Stop after 20 commands or tool calls in total, and report progress.
NOTE: If your output starts to repeat itself, stop and say so."""


def ensure_stop_rules(text, o):
    """Loop guard in code, not by sampling: the expander sometimes leaves the
    STOP RULES out even when asked. Returns (text, added)."""
    if "loop_guard" not in o["addons"] or _RULES.search(_mask_fences(text or "")):
        return text, False
    text = text.rstrip()
    # Output cut off inside a code fence: close it, or the rules would land
    # inside the fence and be invisible to split_stages.
    for fence in ("```", "~~~"):
        if len(re.findall(r"^[ \t]*" + fence, text, re.M)) % 2:
            text += "\n" + fence
    return text + "\n\n" + STOP_RULES_BLOCK, True


GATES_USE = ("Use: paste this whole prompt into your coding agent. It stops at each gate: "
             "reply approve, or say what to change. In a new session, paste it again and "
             "it resumes from the status file.")

# The 4-gate process, after Dex Horthy (HumanLayer). Fixed text, added in code.
# No backticked file paths: the plan lint would read them as invented files.
GATES_BLOCK = """## The 4-gate process

Make every important decision in short documents, approved by the user, before writing implementation code. All documents go in docs/plans/{slug}/.

STATE: first create docs/plans/{slug}/00-status.md. It lists the four gates (pending, in progress, or approved with the date) and a checklist of slices. Update it at every approval and every finished slice. At the start of every session: if that file exists, read every document in the folder, then continue from the first gate that is not approved, or the first unchecked slice. Never redo an approved gate unless the user asks.

APPROVAL RULE: at each gate, write the gate document, show the user at most 10 bullet points of decisions plus the file path, ask exactly "Approve Gate N, or what should change?", and stop. Anything other than a clear yes means: revise the document and ask again. If a later gate shows that an approved decision is wrong, set that gate back to in progress, fix its document, and get approval again. Write no implementation code before the Gate 4 slice plan is approved.

GATE 1, PRODUCT (01-product.md): the user's problem in the user's own words; one measurable success metric and how it is measured; a 3 to 6 sentence announcement of the finished feature; one plain HTML mockup per screen in the mockups folder, or "no UI". No databases, endpoints, files or technology at this gate. Settle the OPEN QUESTIONS above that belong here.

GATE 2, ARCHITECTURE (02-architecture.md): read the relevant existing code first, starting with KNOWN CONTEXT if present. The modules touched and how; endpoints; data changes with outlines of the queries; the end-to-end flow; external services and environment variable NAMES, never values.

GATE 3, PROGRAM DESIGN (03-program-design.md): every file to create or change, with its full relative path; types and function signatures without bodies; the call order of each main flow; test names, each with what it asserts; a numbered list of the decisions you are least sure of.

GATE 4, VERTICAL SLICES (04-slices.md): a numbered slice plan, approved before any code. Slice 1 is a thin end-to-end path that runs, with stubbed or hard-coded parts. Slice 2 makes the main path real. Each later slice adds one capability and ends in a state that runs and passes its tests. Never build one layer at a time (all the data layer, then all the API, then all the UI).

AFTER EACH SLICE: run the whole test suite, paste the raw output, tick the slice in 00-status.md, and stop for the user."""

_TRIVIAL = re.compile(r"^(?:READ AS:[^\n]*\n\s*)?TRIVIAL: no gates needed", re.I)
_SLUG = re.compile(r"docs/plans/([a-z0-9][a-z0-9-]{0,60})/")


def ensure_gates(text, o):
    """The fixed 4-gate process, added in code around the model's header.
    Returns (text, added). A TRIVIAL answer is left as a plain work order."""
    if o["shape"] != "four_gate" or not text or _TRIVIAL.search(text.lstrip()):
        return text, False
    m = _SLUG.search(text)
    slug = m.group(1) if m else "feature"
    # Without a project map the model sometimes still writes an empty section.
    text = re.sub(r"(?im)^KNOWN CONTEXT:\s*(?:none|n/?a|not available|no project map)\b[^\n]*\n?", "", text)
    block = GATES_BLOCK.format(slug=slug)
    if "loop_guard" in o["addons"]:
        # A tool-call budget for the whole feature would stop the build halfway.
        block += ("\n\nThe STOP RULES below apply to each gate and each slice separately: "
                  "the command budget restarts at every gate and every slice.")
    return GATES_USE + "\n\n" + text.rstrip() + "\n\n" + block, True


def split_stages(text, attach_rules=False):
    """Cut chained-stage output into separately copyable parts.

    Returns None unless there are at least 2 stage headings, so anything that
    does not look like stages stays one box. The STOP RULES section is cut out
    wherever it appears (before, between or after the stages) and ends at the
    next heading. With attach_rules it is appended to every stage, so each
    pasted stage carries it (a small model forgets rules it saw prompts ago).
    """
    text = text or ""
    masked = _mask_fences(text)
    rules = ""
    m = _RULES.search(masked)
    if m:
        nxt = _HEADING.search(masked, m.end())
        r_end = nxt.start() if nxt else len(text)
        rules = text[m.start():r_end].strip()
        text, masked = text[:m.start()] + text[r_end:], masked[:m.start()] + masked[r_end:]
    heads = list(_STAGE.finditer(masked))
    if len(heads) < 2:
        return None
    end = len(text)
    stages = []
    for i, h in enumerate(heads):
        body = text[h.start():(heads[i + 1].start() if i + 1 < len(heads) else end)].strip()
        title = re.sub(r"^#+\s*\**\s*", "", h.group(0)).strip(" *")
        stages.append({"n": int(h.group(1)), "title": title,
                       "text": body + ("\n\n" + rules if attach_rules and rules else "")})
    return {"intro": text[:heads[0].start()].strip(), "stages": stages,
            "rules": rules, "rules_attached": bool(attach_rules and rules)}

# ---------------------------------------------------------------------------
# project map summary (0.5.0)
# ---------------------------------------------------------------------------

ENTRY_NAMES = {"main.py", "app.py", "server.py", "manage.py", "cli.py", "__main__.py",
               "index.html", "index.js", "index.ts", "main.js", "main.ts", "main.go",
               "main.rs", "lib.rs", "package.json", "pyproject.toml", "requirements.txt",
               "setup.py", "go.mod", "Cargo.toml", "Dockerfile", "docker-compose.yml",
               "Makefile", "README.md"}


def map_summary(index):
    """A short, deterministic overview of an index: what is in the project."""
    # A pushed index comes from another machine over the LAN: do not trust its
    # shape. Non-dict entries count as plain files; non-list defs as none.
    raw = index.get("files") if isinstance(index.get("files"), dict) else {}
    files = {}
    for r, e in raw.items():
        e = e if isinstance(e, dict) else {}
        files[str(r)] = {"doc": e.get("doc") if isinstance(e.get("doc"), str) else "",
                         "defs": e.get("defs") if isinstance(e.get("defs"), list) else []}
    rels = sorted(files)
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(index.get("scanned_at", 0)))
    out = [f"Project: {index.get('root')}",
           f"{index.get('file_count', len(rels))} files, indexed {when}"
           + (" (from another machine)" if index.get("remote") else "")
           + (", index truncated" if index.get("truncated") else "")]

    def top(counter, n):
        return ", ".join(f"{k} ({v})" for k, v in
                         sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n])

    folders, types = {}, {}
    for r in rels:
        parts = r.split("/")
        key = parts[0] + "/" if len(parts) > 1 else "(top level)"
        folders[key] = folders.get(key, 0) + 1
        ext = pathlib.PurePosixPath(r).suffix.lower() or "(no extension)"
        types[ext] = types.get(ext, 0) + 1
    out += ["", "Folders: " + top(folders, 12), "File types: " + top(types, 10)]

    entries = [r for r in rels if r.rsplit("/", 1)[-1] in ENTRY_NAMES and r.count("/") <= 1]
    if entries:
        out += ["", "Likely entry points and config: " + ", ".join(entries[:15])]
    readme = next((r for r in rels if r.lower() in ("readme.md", "readme")), None)
    doc = (files[readme].get("doc") or "").strip() if readme else ""
    if doc and not doc.startswith("<"):   # an HTML banner line says nothing
        out.append(f"README says: {doc}")
    busiest = sorted((r for r in rels if files[r].get("defs")),
                     key=lambda r: (-len(files[r]["defs"]), r))[:8]
    if busiest:
        out += ["", "Files with the most definitions or headings:"]
        out += [f"  {r} ({len(files[r]['defs'])})" for r in busiest]
    return "\n".join(out)

# ---------------------------------------------------------------------------
# presets
# ---------------------------------------------------------------------------

BUILTIN_PRESETS = {
    "MiniCPM coder": {"shape": "stages", "small_model": True,
                      "addons": ["loop_guard"], "plain": "strict"},
    "Claude build": {"shape": "work_order", "addons": ["test_first", "self_review"],
                     "format": "xml"},
    "Fix my writing": {"shape": "fix_writing"},
    "Requirements": {"shape": "requirements", "addons": ["ask_first"], "plain": "pragmatic"},
    "Image prompt": {"shape": "image", "addons": ["alternatives"]},
}
MAX_PRESETS = 100
KEEP_HISTORY = 20
_lock = threading.Lock()


def _paths(store_dir):
    d = pathlib.Path(store_dir)
    return d / "presets.json", d / "presets-history"


def _read(path):
    """(presets dict, error). A missing file is simply empty. An unreadable or
    malformed one is an ERROR, never silently empty: treating it as empty would
    let the next save overwrite every preset in it."""
    if not path.exists():
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, f"{path.name} could not be read ({e})"
    presets = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(presets, dict) or not all(isinstance(v, dict) for v in presets.values()):
        return {}, f"{path.name} is not in the expected format"
    return presets, None


def _fix_hint(path):
    return (f" Saved presets are disabled until it is fixed. Earlier copies are in "
            f"{path.parent.name}/presets-history/.")


def list_presets(store_dir):
    path, _ = _paths(store_dir)
    user, err = _read(path)
    out = {
        "builtin": [{"name": n, "opts": normalize(p)} for n, p in BUILTIN_PRESETS.items()],
        "user": [{"name": n, "opts": normalize(v.get("opts")), "saved_at": v.get("saved_at", 0),
                  "version": v.get("version", "")} for n, v in sorted(user.items())],
    }
    if err:
        out["warning"] = err + _fix_hint(path)
    return out


def _clean_name(name):
    name = re.sub(r"[\x00-\x1f\x7f]", "", name if isinstance(name, str) else "").strip()
    if not name or len(name) > 60:
        return None, "preset name must be 1 to 60 characters"
    if name in BUILTIN_PRESETS:
        return None, f"'{name}' is a built-in preset; pick another name"
    return name, None


def change_preset(store_dir, action, name, opts=None, version=""):
    """Save or delete one user preset. Keeps a copy of the previous file."""
    name, err = _clean_name(name)
    if err:
        return {"error": err}
    path, hist = _paths(store_dir)
    with _lock:
        presets, rerr = _read(path)
        if rerr:
            return {"error": rerr + _fix_hint(path)}
        if action == "save":
            if name not in presets and len(presets) >= MAX_PRESETS:
                return {"error": f"limit of {MAX_PRESETS} presets reached"}
            presets[name] = {"opts": normalize(opts), "saved_at": int(time.time()),
                             "version": version}
        elif action == "delete":
            if name not in presets:
                return {"error": f"no preset named '{name}'"}
            del presets[name]
        else:
            return {"error": "action must be save or delete"}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                hist.mkdir(exist_ok=True)
                # A sequence number, not a clock reading: the clock can jump
                # backward (time sync, DST), a counter cannot, so pruning by
                # name always removes the oldest copies.
                # Prune only names in this exact format, so files named any
                # other way (such as 0.4.0's clock-based names) can never
                # crowd out or outlast the new copies.
                ours = sorted((int(m.group(1)), f) for f in hist.glob("presets-*.json")
                              if (m := re.fullmatch(r"presets-(\d{8})\.json", f.name)))
                seq = (ours[-1][0] if ours else 0) + 1
                (hist / f"presets-{seq:08d}.json").write_bytes(path.read_bytes())
                for _, old in ours[:max(0, len(ours) + 1 - KEEP_HISTORY)]:
                    old.unlink()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"schema": SCHEMA, "presets": presets}, indent=1),
                           encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            return {"error": f"could not save presets: {e}"}
    return {"ok": True}
