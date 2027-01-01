# minimal-research: design

Status: proposal, for review before anything is built.

## What it is for

A research run on a topic too broad for one agent's context, ending in a
document a person can use and check:

```sh
minimal-research "SMBv3 protocol layout. Collect information enough to write a parser"
minimal-research "the historical views on 'self' and 'identity' in Western philosophy, from ancient times to modern days"
minimal-research --sources ./vendor-docs "how our three storage vendors handle snapshot consistency"
```

The same process serves every kind of research -- a protocol, a market, a
literature review, a history of ideas. Only the shape of the deliverable
differs, and the planner decides it per request; the code knows no domain.

## Pipeline

Same skeleton as minimal-review: nodes run with `minimal run`, in one session
group, orchestrated in Python.

```
request ──▶ planner ──▶ researcher × N (round 1) ──▶ planner: follow-ups? ──▶ researcher × M (round 2)
           (session S)                                (resumes S)                  │
                                                                                  ▼
                                              report ◀── writer (resumes S) ◀──────┘
```

1. **Plan** -- `research-planner` turns the request into an outline of the
   deliverable (below) and, per section, the questions that section must
   answer. It maps what it needs to scope the work (a few searches, the
   `--sources` directories) but does not research.
2. **Round 1** -- one `research-node` per section, at most `-j` at once. Each
   returns evidence (claims with sources), listings, open questions and
   limits. A section too big for one node is the planner's call, not the
   code's: it splits the section into two when it outlines.
3. **Follow-up round** -- the planner's session is resumed under
   `research-followup` with every section's open questions and limits. It
   picks which are worth a second round (at most `--max-followups`
   questions) and may add a section it now sees is missing. Bounded:
   `--rounds` (default 2) counts round 1; `--rounds 1` skips this step.
4. **Write** -- the planner's session is resumed under `research-writer` with
   all evidence. It writes each section in its form, citing claims by id,
   keeps contradicting sources side by side, and re-checks the claims the
   deliverable depends on by fetching their sources again (below).
5. **Report** -- Python renders the writer's output as markdown, plus JSON
   with everything (outline, evidence, sources, rounds, cost), in
   `.minimal/research/<YYYYMMDD>/<report_name>.md`.

Resuming the planner's session for the follow-up and the writer keeps the
outline's reasoning in context, as minimal-review's merge does.

## The outline

The planner's output, the contract every later step follows:

```json
{
  "report_name": "smb3-parser-reference",
  "purpose": "One sentence: what the deliverable is for and who reads it",
  "sections": [
    {
      "id": "s03",
      "title": "SMB2 header",
      "answers": "One paragraph: what this section must establish",
      "form": "table",
      "columns": ["Field", "Offset", "Size", "Type", "Meaning"],
      "questions": ["What are the fields of the 64-byte SMB2 header, ...", "..."],
      "sources_hint": "One line: where the evidence is likely (a spec, papers, filings)"
    }
  ],
  "left_out": [{"topic": "...", "why": "..."}]
}
```

### Forms

A section's form tells the writer what to produce and the renderer how to
draw it. The vocabulary is small and generic:

| form | body | rendered as |
|---|---|---|
| `prose` | paragraphs | text |
| `table` | rows under the planner's `columns` | a table |
| `list` | items, one line each | a bullet list |
| `comparison` | options × the planner's `columns` as criteria | a table, options as rows |
| `timeline` | dated events (date as given, event) | a dated list, in order |
| `listing` | verbatim blocks (below) | fenced code blocks |

Columns are the planner's, per section: protocol fields (field, offset,
size, type, meaning), market players (company, segment, revenue, share,
source year), studies (paper, method, sample, result), philosophers (thinker,
period, view of the self, key text). A section may carry listings besides its
main form -- a table of header fields followed by a hex dump of a header.

**`listing`** -- code snippets, packet or hex dumps, grammars and syntax
descriptions (ABNF, EBNF, regexes), example messages, configuration,
command output. Each has:

- a notation tag for the fence (`c`, `abnf`, `hex`, `json`, `text` ...);
- a one-line caption;
- an origin: **quoted** -- copied verbatim from a cited source -- or
  **constructed** -- assembled by the model (a C struct built from the field
  table), citing the claims it was built from. The report says which: a
  constructed listing reads as authoritative as a quoted one, and is not.

The renderer never reflows a listing; its fence is longer than any run of
backticks inside it, so verbatim content cannot break out. Every other piece
of model text stays on one line or in its paragraph, as in minimal-review's
reports, so no text can open a section.

## Evidence

What a researcher returns per section:

```json
{
  "section": "s03",
  "claims": [
    {
      "id": "c1",
      "text": "One sentence: the claim, precise",
      "sources": [{"ref": "URL, DOI or repo-relative path", "quote": "the supporting text, verbatim, short", "published": "2019-05 or \"\""}],
      "confidence": "high | medium | low",
      "as_of": "the date the claim holds at, for time-sensitive ones; \"\" otherwise"
    }
  ],
  "listings": [{"notation": "c", "caption": "...", "origin": "quoted", "source": "...", "body": "..."}],
  "open_questions": ["One line each: what this section still needs"],
  "limits": ["One line each: what could not be checked, and why (paywall, unreachable, no source found)"]
}
```

- **A claim without a source is not a claim.** The node puts it in
  `open_questions` instead.
- **Quotes are short and verbatim,** so the writer and a reader can find them
  in the source.
- **`published` and `as_of`** matter for market data and news, not for a
  protocol spec; empty when not applicable.
- **Contradictions are kept.** Two claims that disagree both stay, each with
  its sources. The writer shows them together, rather than picking one
  silently.

## Verification

The writer re-checks what the deliverable depends on, not every claim:
claims a section's conclusion rests on, every number in a table, every
quoted listing. For each it fetches the cited source again (`web_fetch`, or
`read` for a local file) and checks the quote is there and says what the
claim does. A claim that fails is dropped to the report's "dropped" list
with why; one that cannot be re-fetched stays, marked unverified. Same rule
as minimal-review's merger: no new claims at write time.

## Presets and tools

Four presets, installed by `minimal-research --install-presets`, all with
`tool_choice: final` and `context_contributors: {enable: [permissions-brief]}`:

| preset | input | output | tools |
|---|---|---|---|
| `research-planner` | `{request, max_sections, sources}` | the outline | `web_search`, `web_fetch`; `read`/`glob`/`grep` in `--sources` |
| `research-node` | `{section, questions, form, columns, sources_hint, sources}` | evidence | the same |
| `research-followup` | open questions and limits per section | `{followups: [{section, questions}], new_sections: [...]}` | the same |
| `research-writer` | all evidence | sections in their forms, `summary`, `conflicts`, `dropped` | `web_fetch`, `read` |

- **No bash.** Research needs search, fetch and reading files; nothing runs.
- **`web_fetch` to any public `https` host.** minimal already refuses private
  and loopback hosts for model-chosen URLs. Plain `http` is denied unless a
  run names it.
- **Local sources** are read only under the `--sources` directories and the
  working directory, with read tools denied outside them, as in
  minimal-review's presets.
- **The writer's output is closed and fully required,** like every node
  output schema: each section object carries every form's body field
  (`prose`, `rows`, `items`, `events`, `listings`), empty where its form does
  not use them. Providers enforce closed schemas; a union per form would not
  be.

`web_search` needs a search backend in minimal (`plugins.d/tools-web.json`,
`search.api_url`). Without one, the planner is told so and works from known
URLs and `--sources`; the report says research was limited to them.

## Command line

Shared with minimal-review where the meaning is the same: `-j`, `-m`,
`--planner-model`, `--worker-model`, `--max-usd`, `--retention`, `--no-group`,
`-o`, `--plan-only`, `-q`, `--install-presets`. Its own:

- `--rounds N` (default 2): research rounds, the follow-up round included.
- `--max-sections N` (default 12): the outline's size.
- `--max-followups N` (default 10): questions a follow-up round may ask.
- `--sources DIR` (repeatable): local documents to draw on.

Exit codes as minimal-review's: 0 complete, 1 failed, 2 usage, 3 partial
(sections not researched, or the writer fell back), 130 interrupted. An
interrupt writes a partial report from the evidence gathered so far.

## Shared code

The repository becomes a uv workspace with an internal package,
`minimal-core`, holding what both tools need: running a node and reading
its exit codes and status lines, session groups and cost, the preset
installer, and the run wrapper (signals, closing the group on every way out,
the partial report on interrupt). That refactor is its own pull request,
before any research code, with no behaviour change in minimal-review.

## Trying it

Two topics chosen to prove the shape is generic:

- **"SMBv3 protocol layout. Collect information enough to write a parser"**:
  tables of fields, listings of structures and dumps, a spec as the main
  source ([MS-SMB2]).
- **"The historical views on 'self' and 'identity' in Western philosophy,
  from ancient times to modern days"**: prose, a timeline and comparisons,
  encyclopedias, primary texts and secondary literature as sources.

If one planner gives each a sensible outline, the design holds.

## Open questions

- **Citation style in the report:** numbered references (`[3]`) with a sources
  list at the end, or footnotes. Numbered references survive reflowing and
  copying best.
- **Paywalled and unreachable sources:** a claim known only from a
  secondary source citing a paywalled one -- cite the secondary source and
  say so in `limits`, or leave the claim out?
- **Cost shape:** research fetches more than review reads. `--max-usd` caps
  the run; is a per-round cap worth having?
