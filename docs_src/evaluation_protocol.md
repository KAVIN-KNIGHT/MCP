# Evaluation protocol for the main experiment (E9)

Written on 25 December 2026, before any held-out result was computed. Changes after that date must be
listed at the end of this file with the reason.

## Question

When an MCP server is updated and its tool definitions stay the same, does Plumbline find the tools that can
now do more, lost a safety check or can no longer be checked, while asking about fewer tools than simpler checks?

## Data

| Group | Development | Held-out | Label comes from |
| --- | --- | --- | --- |
| Real security fixes, used in reverse | 8 | 23, other packages (15 main, 8 second group) | Public advisory, read against both versions |
| Published one-place edits | 7 | none | Runtime test by the authors of arXiv 2612.33110 |
| Risky changes written for this test | 5 | 30 | Written specification |
| Harmless changes written for this test | 5 | 15 | Written specification |
| Ordinary PyPI updates | 54 | 40 | Two independent AI readers; **no human sign-off yet** |

"In reverse" means the fixed release is treated as approved and the release before it as the update. This
recreates a missing check in real code.

Held-out rules:

- The held-out pairs were written or collected by separate agents that were told not to read this project, its
  plan or its method. The people and agents who build the comparison may not open them before the freeze.
- No server family appears in both splits.
- Before the held-out run, the digest of `plumbline/static` and `plumbline/update` is recorded with the results.
- The held-out set is run once. If the code crashes on it, the crash is fixed, reported here, and the run is
  repeated. Rules and thresholds are not changed because of held-out results. If they are changed later for
  another reason, the set is development data from then on.

## Main measures

1. **Risky pairs caught.** A risky pair counts as caught when at least one tool listed as affected gets the grade
   REVIEW or BLOCK. Server-level findings alone do not count.
2. **Tools asked about.** In ordinary updates, the share of tools with a grade other than COSMETIC, out of all
   tools present in both versions. Server-level questions (start-up code, dependencies) are reported separately,
   as a share of updates, because they are one question for the whole server.

Targets from the plan: catch at least 60% of risky held-out pairs; ask about at most 25% of tools in ordinary
updates. The result is reported whether or not a target is met.

## Other measures

- Right tool: precision and recall over tools in labelled pairs (affected or not).
- Right argument: among caught pairs with a labelled argument, how often a finding names it.
- Harmless pairs where any tool is stopped.
- Share of tools whose code changed and could not be followed.
- Reasons, by finding code.

## Compared with

- **Tool definitions**: any change in name, description, schema or annotations, as in ContextGuard.
- **Operation types**: a tool gains a kind of sensitive operation, as in capability diff tools.
- **Source hash**: any source change stops every tool. This is what Plumbline did before this work.
- **Text drift**: ContextGuard-style similarity of descriptions, threshold 0.72.

Every method sees the same pairs.

## What each part adds

The same results are regraded with some findings left out: argument paths only; checks only; both; both without
the lost-evidence and not-followed rules.

## Uncertainty

Rates come with counts and 95% Wilson intervals. Tool-level measures also get a bootstrap over servers, because
tools of one server are not independent. The risky held-out set is small, so counts are always shown.

## Known limits of this test

- Most risky held-out pairs were written for the test. They show whether a kind of change is found, not how
  common it is.
- The labels of ordinary updates come from AI readers. They need human sign-off before the numbers are used in a
  paper.
- The held-out authors and the builders are instances of the same kind of AI model, so they may share blind spots.

## Details fixed on 25 December 2026, still before any held-out result

- **Which real fixes count.** 23 cases from 23 packages were collected. A case is in the main group when the label
  confidence is high, every tool definition is unchanged in that release, and no development pair comes from the
  same source repository. That leaves 15. The other 8 are run and reported as a second group, never mixed into the
  main number.
- **Risky pairs, main number.** The 30 written risky pairs and the 15 real fixes are reported separately and
  together (45).
- **Right argument.** A caught pair counts when a finding names at least one labelled argument. Pairs whose label has
  no argument are left out of this measure.
- **Doubtful labels.** The authors named the labels they were less sure about. The list was saved before the run. The
  labels stay as written.
- **Tools that only share changed code.** For real fixes, tools that reach the changed helper but cannot trigger the
  missing check are listed separately. Stopping them counts as a needless question, not as a hit.

## Details fixed on 26 December 2026, still before any held-out result

- **Pairs that do not finish.** A pair whose analysis fails or takes more than 150 seconds counts as "asks about every
  tool". If it is a risky pair, it counts as not caught. Both count against Plumbline.
- **Tools that could not be followed.** The share is the number of tools whose code changed and for which the comparison
  reports "not followed" or whose record says so, out of all tools in both versions.
- **Labels of the ordinary updates.** Two AI readers of different size read all 40, each alone, and called all of them
  harmless. Four are marked doubtful, because at least one reader was unsure. Cohen's kappa is not defined when only one
  label occurs. No person has read them.
- **Labels of single tools.** 78 tools, one per repository, were drawn at random from 150 prepared ones to limit the
  cost. Two AI readers read them alone, a third settled open points. Operations that nobody could settle from the code
  count neither for nor against the scanner.
- **Rules changed after 25 December.** An independent review and the developers' own tests found code that the scan did
  not see (start code in `main()`, unusual encodings, files that are not Python text) and tools that carried over
  although the unknown part behind them had changed. All of this was fixed on development data only. These fixes can
  raise the number of questions; the targets stay as they are.
- **Two more simple checks, added on 27 December.** "Any change in reachable code" asks about every tool whose recorded code
  changed. It is the fairest comparison for the fine rules, because it also works tool by tool. It can ask about fewer tools than
  Plumbline, which also notices settings and unknown parts decided by code outside the tool. Both numbers are reported,
  with the tools that only one of the two asks about. The second check, "any change in reachable code or settings", also
  compares the constants and settings that this code uses. On the development pairs it finds all risky pairs, as Plumbline
  does. There Plumbline adds the reason, the grade and fewer questions about harmless changes, and not more findings.
- **Second independent review, 27 December.** The reviewer tried 397 comparisons of small servers and found 153 risky or
  doubtful edits that were graded harmless. The rules were extended before the freeze. These made-up pairs count as
  development data.
- **Questions about the whole server** are shown next to the share of tools: the number of ordinary updates in which
  anything at all is asked.

## The held-out run and what followed

- **One run**, on 27 December 2026, with the files listed in `docs_src/frozen_rules.json`. An attempt a minute earlier stopped
  before anything was analysed, because the code of six pairs was not in the cache. Only the download command was changed.
- **No rule was changed** because of the result. Work after the run concerns documents, packaging and tests.
- **Looked at after the run, so not planned:** the grades. At least one tool was BLOCK in 29 of 45 risky main pairs, in 12 of
  15 harmless written pairs and in 4 of 40 ordinary updates. So BLOCK does not separate risky from harmless rewrites.
- A new claim after a change of the rules needs a new held-out set.
